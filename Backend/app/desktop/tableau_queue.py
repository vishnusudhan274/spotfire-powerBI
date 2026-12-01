"""Which Tableau run is waiting to be measured by the Desktop extension.

The extension (running inside the dashboard in Tableau Desktop) polls /v1/tableau-extension/pending.
A run is waiting when it is a Tableau run, has journey steps, has no results measured in Tableau yet and
nobody has claimed it. Claiming is recorded per run so two extension windows never run the same journey,
and a failed attempt is not repeated in a loop: a person asks again with reset().

State file per run: tableau_measure.json  {"status": "claimed"|"done"|"failed", "at": iso, "message": str}
Pure file handling: no database, no network.
"""
from __future__ import annotations

import datetime as dt
import time
from typing import Any, Optional

from app.desktop import spotfire_sheet as SS
from app.desktop import store
from app.desktop.settings import runs_dir

STATE = "tableau_measure.json"
CLAIM_TIMEOUT_S = 15 * 60       # a claimed run whose extension vanished is offered again after this


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _age_s(iso: str) -> float:
    try:
        return time.time() - dt.datetime.fromisoformat(iso).timestamp()
    except ValueError:
        return 0.0


def state(run_id: str) -> dict[str, Any]:
    return store.read_json(run_id, STATE) or {}


def _set(run_id: str, status: str, message: str = "") -> dict[str, Any]:
    s = {"status": status, "at": _now(), "message": message}
    store.write_json(run_id, STATE, s)
    return s


def _is_tableau_with_steps(run_id: str) -> bool:
    plan = store.read_json(run_id, "plan.json")
    return bool(plan) and plan.get("sourcePlatform") == "tableau" and bool(SS.plan_rows(plan))


def _already_measured(run_id: str) -> bool:
    plan = store.read_json(run_id, "plan.json")
    got = SS.load_values(run_id, plan) if plan else None
    return bool(got and got.get("evidence") == "measured" and got.get("filled"))


def is_pending(run_id: str) -> bool:
    if not _is_tableau_with_steps(run_id):
        return False
    s = state(run_id)
    if s.get("status") == "requested":        # a person asked to measure again: overrides earlier results
        return True
    if s.get("status") == "claimed" and _age_s(s.get("at", "")) < CLAIM_TIMEOUT_S:
        return False
    if s.get("status") in ("done", "failed"):
        return False
    return not _already_measured(run_id)


def pending_run() -> Optional[str]:
    """Newest waiting Tableau run, or None."""
    root = runs_dir()
    if not root.exists():
        return None
    dirs = sorted((d for d in root.iterdir() if d.is_dir() and (d / "plan.json").exists()),
                  key=lambda d: (d / "plan.json").stat().st_mtime, reverse=True)
    for d in dirs:
        try:
            if is_pending(d.name):
                return d.name
        except (OSError, ValueError):
            continue
    return None


def claim(run_id: str) -> dict[str, Any]:
    if not _is_tableau_with_steps(run_id):
        raise ValueError("This run is not a Tableau run with journey steps.")
    return _set(run_id, "claimed")


def finish(run_id: str, ok: bool, message: str = "") -> dict[str, Any]:
    return _set(run_id, "done" if ok else "failed", message[:500])


def reset(run_id: str) -> dict[str, Any]:
    """Ask for the journeys to be measured again (the extension picks the run up on its next poll)."""
    if not _is_tableau_with_steps(run_id):
        raise ValueError("This run is not a Tableau run with journey steps.")
    return _set(run_id, "requested")


def status(run_id: str) -> dict[str, Any]:
    plan = store.read_json(run_id, "plan.json")
    s = state(run_id)
    got = SS.load_values(run_id, plan) if plan else None
    return {"run_id": run_id, "tableau": _is_tableau_with_steps(run_id),
            "state": s.get("status") or ("measured" if _already_measured(run_id) else "waiting"),
            "message": s.get("message", ""), "at": s.get("at"),
            "evidence": (got or {}).get("evidence") or ("computed" if plan else ""),
            "filled": (got or {}).get("filled", 0), "total": (got or {}).get("total"),
            "problems": (got or {}).get("problems", [])[:20]}
