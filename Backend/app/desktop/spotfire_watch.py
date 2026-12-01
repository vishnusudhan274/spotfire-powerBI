"""Pick up Spotfire results files dropped in the inbox folder and re-run the journey comparison.

process_run(run_id)  - compare one run now (used by the 'Compare now' button and by the watcher)
watch_loop()         - background task started with the backend; every few seconds it looks for a new or
                       changed results file and, if the Power BI Desktop results are already in, replays.
A results file is processed once per content hash (desktop_runs/<run>/spotfire_ingested.json), so a backend
restart never repeats work and a changed file is picked up again.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import os
import time
from typing import Any, Optional

from sqlalchemy import select

from app.db import SessionLocal
from app.db_models import RunRecord
from app.desktop import spotfire_sheet as SS
from app.desktop import stages, store
from app.rls import set_tenant_context

log = logging.getLogger(__name__)
_STATE = "spotfire_ingested.json"


def _lookup(run_id: str) -> Optional[dict]:
    meta = store.read_json(run_id, "meta.json") or {}
    tenant = meta.get("tenantId")
    if not tenant:
        return None
    with SessionLocal() as s:
        set_tenant_context(s, tenant)
        run = s.execute(select(RunRecord).where(RunRecord.tenant_id == tenant, RunRecord.id == run_id)).scalars().first()
        if run is None:
            return None
        return {"tenant": tenant, "project_id": run.project_id, "application_id": run.application_id,
                "snapshot_id": run.snapshot_id}


def inbox_status(run_id: str) -> dict[str, Any]:
    """What the UI shows: the script, the inbox folder and what was found in it."""
    plan = store.read_json(run_id, "plan.json")
    out: dict[str, Any] = {
        "inbox": str(SS.inbox_dir().resolve()), "outbox": str(SS.outbox_dir().resolve()),
        "scriptReady": SS.script_path(run_id).exists(), "planReady": plan is not None,
        "requireResults": SS.require_results(), "fileFound": False, "steps": 0,
        "powerBiResultsReceived": store.has_results(run_id), "lastIngested": store.read_json(run_id, _STATE)}
    if plan is None:
        return out
    out["steps"] = len(SS.plan_rows(plan))
    path, problems = SS.find_file(run_id)
    out["problems"] = problems
    if path is None:
        return out
    try:
        info = SS.read_values(path, plan)
    except Exception as exc:  # noqa: BLE001
        out["problems"] = problems + [f"{path.name}: {exc}"]
        return out
    try:
        out["screens"] = SS.captures(SS.parse_results(path.read_bytes()), run_id)
    except (OSError, ValueError):
        out["screens"] = []
    out.update(fileFound=True, fileName=path.name, filled=info["filled"], total=info["total"],
               modified=dt.datetime.fromtimestamp(path.stat().st_mtime, dt.timezone.utc).isoformat(timespec="seconds"),
               problems=problems + info["problems"], hash=SS.file_hash(path))
    return out


async def process_run(run_id: str) -> dict[str, Any]:
    """Compare the run's journeys using the results file currently in the inbox."""
    ctx = await asyncio.to_thread(_lookup, run_id)
    if ctx is None:
        return {"ok": False, "message": "Run not found."}
    if not store.has_results(run_id):
        return {"ok": False, "message": "Power BI Desktop results have not arrived yet; the Spotfire results will be used "
                                        "automatically when they do."}
    status, summary = await stages._replay(ctx["tenant"], ctx["project_id"], ctx["application_id"], run_id,
                                           ctx["snapshot_id"])
    found = await asyncio.to_thread(SS.find_file, run_id)
    state = {"at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "status": status,
             "summary": summary, "file": found[0].name if found[0] else None,
             "hash": SS.file_hash(found[0]) if found[0] else None}
    await asyncio.to_thread(store.write_json, run_id, _STATE, state)
    return {"ok": status == "COMPLETED", "status": status, "message": summary}


def _scan(seen: dict[str, tuple[float, int]]) -> list[str]:
    """Run ids whose inbox results file is new or changed since it was last processed."""
    todo: list[str] = []
    for p in SS._candidate_files():
        try:
            st = p.stat()
        except OSError:
            continue
        sig = (st.st_mtime, st.st_size)
        if seen.get(str(p)) == sig or time.time() - st.st_mtime < 2:  # unchanged, or still being written
            continue
        seen[str(p)] = sig
        try:
            rid = SS._run_id_of(p)
            if rid and (store.read_json(rid, _STATE) or {}).get("hash") != SS.file_hash(p):
                todo.append(rid)
        except Exception as exc:  # noqa: BLE001
            log.warning("Spotfire inbox: cannot read %s (%s)", p.name, exc)
            seen.pop(str(p), None)  # try again next round (file may still be copying)
    return list(dict.fromkeys(todo))


async def watch_loop() -> None:
    if (os.getenv("ASSUREBI_SPOTFIRE_WATCH") or "1").strip().lower() in ("0", "false", "no"):
        return
    interval = float(os.getenv("ASSUREBI_SPOTFIRE_POLL_SEC") or 10)
    SS.inbox_dir().mkdir(parents=True, exist_ok=True)
    SS.outbox_dir().mkdir(parents=True, exist_ok=True)
    log.info("Watching the Spotfire inbox: %s", SS.inbox_dir().resolve())
    seen: dict[str, tuple[float, int]] = {}
    while True:
        try:
            for rid in await asyncio.to_thread(_scan, seen):
                if not store.has_results(rid):
                    seen.clear()  # Power BI results not in yet: look at this file again later
                    continue
                res = await process_run(rid)
                log.info("Spotfire results for %s: %s", rid, res.get("message"))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("Spotfire inbox watcher round failed")
        await asyncio.sleep(interval)
