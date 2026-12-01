"""Apply saved journey definitions to a run that is already built, and queue it for Power BI Desktop.

What Save does for the run (all backend, nothing is shown in the UI):
  1. the run's plan gets the defined journeys (plan.json + the plan kept in the database)
  2. the expected values typed in the form become the approved Journey Oracle of the workbook
  3. the Power BI package gets the new assurebi/journeys.json
  4. old Power BI results are removed, so the run is "pending" again
  5. the run gets a new revision; the watcher (watch_assurebi.ps1) treats a new revision as a new job,
     runs the steps in Power BI Desktop and uploads the results; the replay then compares everything
  6. the Spotfire script for these steps is (re)written into spotfire_outbox
"""
from __future__ import annotations

import datetime as dt
import json
import zipfile
from typing import Any

from app.desktop import journey_oracle as JO
from app.desktop import spotfire_sheet as SS
from app.desktop import store
from app.desktop.plan import build_defined_journeys

SAVED = "journeys_saved.json"
REPLAYED = "journeys_replayed.json"
_RESET = ("results.json", "journey_result.source.json", REPLAYED, "spotfire_ingested.json")


def revision(run_id: str) -> int:
    return int((store.read_json(run_id, SAVED) or {}).get("revision", 0))


def journeys_payload(plan: dict) -> dict:
    """Same shape as assurebi/journeys.json written at Build (pbip.bundle_files)."""
    return {"journeys": [{"id": j["id"], "name": j["name"],
                          "steps": [{"step_number": s["step_number"], "requested_action": s["requested_action"],
                                     "dax": s["dax"], "measures": [m["measure"] for m in s["measures"]]}
                                    for s in j["steps"]]} for j in plan.get("journeys", [])]}


def oracle_entries(defs: list[dict], built: list[dict]) -> list[dict]:
    entries: list[dict] = []
    for d, j in zip(defs, built):
        for sd, st in zip(d["steps"], j["steps"]):
            exp = sd.get("expected") or {}
            by_name = {m["measure"].lower(): m for m in st["measures"]}
            for name, value in exp.items():
                m = by_name.get(name.lower())
                if m is None:
                    raise ValueError(f"Journey '{d['name']}', step {st['step_number']}: an expected value was given "
                                     f"for '{name}', which this step does not read.")
                entries.append({"journey_id": j["id"], "step_number": st["step_number"], "metric_id": m["metric_id"],
                                "metric": m["measure"], "expected_value": value, "approval_status": "APPROVED",
                                "tolerance_pct": sd.get("tolerance_pct") or "0"})
    return entries


def _sync_oracle(tenant_id: str, application_id: str, snapshot_id: str, entries: list[dict], saved_by: str) -> int:
    if entries:
        JO.save(tenant_id, application_id, snapshot_id, entries, saved_by)
    else:                                                    # nothing typed: no stale expected values stay behind
        JO._path(tenant_id, application_id, snapshot_id).unlink(missing_ok=True)
    return len(entries)


def _rewrite_package(run_id: str, plan: dict) -> None:
    pkg = store.package_path(run_id)
    if not pkg.exists():
        return
    new = json.dumps(journeys_payload(plan), indent=2).encode("utf-8")
    tmp = pkg.with_suffix(".tmp")
    with zipfile.ZipFile(pkg) as zin, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            zout.writestr(item, new if item.filename == "assurebi/journeys.json" else zin.read(item.filename))
    tmp.replace(pkg)


def apply_to_run(tenant_id: str, application_id: str, run_id: str, snapshot_id: str, defs: list[dict],
                 tables: dict, saved_by: str, model_measures: list[dict]) -> dict[str, Any]:
    """Raises ValueError / RuntimeError with a plain message when the definitions do not fit the model."""
    plan = store.read_json(run_id, "plan.json")
    if plan is None:                                         # not built yet: Build will use the saved definitions
        built = build_defined_journeys(defs, tables, model_measures)
        _sync_oracle(tenant_id, application_id, snapshot_id, oracle_entries(defs, built), saved_by)
        return {"applied": False}
    built = build_defined_journeys(defs, tables, plan["measures"])
    entries = oracle_entries(defs, built)                    # every check above runs before anything is changed
    _sync_oracle(tenant_id, application_id, snapshot_id, entries, saved_by)

    plan["journeys"], plan["journeySource"] = built, "defined"
    store.write_json(run_id, "plan.json", plan)
    from app.desktop import stages
    meta = stages.load_meta(tenant_id, application_id, run_id)
    if meta:
        meta["plan"] = plan
        meta["refresh"] = {"status": "NotStarted"}
        stages._save(tenant_id, application_id, run_id, stages.PACKAGED, meta)
    _rewrite_package(run_id, plan)

    run_path = store.run_dir(run_id)
    for name in _RESET:
        (run_path / name).unlink(missing_ok=True)
    rev = revision(run_id) + 1
    store.write_json(run_id, SAVED, {"revision": rev, "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")})

    sheet = None
    if SS.plan_rows(plan):
        sheet = str(SS.write_script(run_id, application_id, plan).resolve())
    return {"applied": True, "revision": rev, "expectedValues": len(entries), "script": sheet,
            "steps": sum(len(j["steps"]) for j in built)}


def status(run_id: str) -> dict[str, Any]:
    plan = store.read_json(run_id, "plan.json")
    run_path = store.run_dir(run_id)
    defined = bool(plan) and plan.get("journeySource") == "defined"
    done = run_path / REPLAYED
    ready = (defined and store.has_results(run_id) and done.exists()
             and done.stat().st_mtime >= (run_path / "plan.json").stat().st_mtime)
    return {"planBuilt": plan is not None, "defined": defined, "resultsReceived": store.has_results(run_id),
            "ready": ready, "revision": revision(run_id),
            "steps": sum(len(j["steps"]) for j in (plan or {}).get("journeys", [])) if defined else 0}