"""Pipeline stages for ASSUREBI_TARGET_MODE=DESKTOP.

build    -> PBIP package on disk (status DESKTOP_PACKAGED)
refresh  -> BLOCKED until the Desktop agent has uploaded results, then COMPLETED
compare  -> Spotfire vs Power BI Desktop vs oracle from the uploaded DAX results
replay   -> DAX journey replay persisted through the existing journey persistence
retest   -> same as compare, re-run on the stored results

The pipeline stops at the first non-COMPLETED stage, so a run pauses at 'refresh'
while a person works in Power BI Desktop. Uploading results continues the same
run from 'refresh' (execute_pipeline(from_stage='refresh')).
"""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import secrets
from typing import Any, Optional

from app.desktop import results as R
from app.desktop import store
from app.desktop.plan import build_plan, model_name
from app.desktop.pbip import build_package, zip_files
from app.desktop.settings import enabled, include_visuals, load_settings, public_url
from app.powerbi.model_builder import ModelTooLarge
from app.powerbi.source_data import load_source_tables
from app.powerbi.translator import build_column_index

log = logging.getLogger(__name__)


def _src(plan: dict) -> str:
    """Name of the source platform of this run, for messages."""
    return "Tableau" if (plan or {}).get("sourcePlatform") == "tableau" else "Spotfire"


HANDLED = {"build", "refresh", "compare", "replay", "retest"}
PACKAGED, DEPLOYED = "DESKTOP_PACKAGED", "DEPLOYED"


def handles(stage_key: str) -> bool:
    return enabled() and stage_key in HANDLED


# ----------------------------------------------------------------- DB helpers
def load_meta(tenant_id, application_id, run_id) -> Optional[dict]:
    """Meta of this run's Desktop model; None until Build has recorded it."""
    from app.desktop import persist
    try:
        meta = persist.load_record_meta(tenant_id, application_id, run_id)
    except RuntimeError:
        return None
    return meta if meta.get("mode") == "desktop" else None


def _save(tenant_id, application_id, run_id, status, meta) -> None:
    from app.desktop import persist
    persist.save(tenant_id, application_id, run_id, status, meta)


def verify_token(run_id: str, token: Optional[str]) -> bool:
    m = store.read_json(run_id, "meta.json") or {}
    return bool(token) and bool(m.get("token")) and hmac.compare_digest(str(token), str(m["token"]))


# ---------------------------------------------------------------------- build
def _spotfire_visuals(settings, tenant_id, application_id, snapshot_id, tables, plan_measures=None) -> list[dict]:
    """Visuals of the Spotfire file that can be built in the Power BI report (a failure here never fails the build).
    Switch off with ASSUREBI_DESKTOP_SPOTFIRE_VISUALS=0."""
    if (os.getenv("ASSUREBI_DESKTOP_SPOTFIRE_VISUALS") or "1").strip().lower() in ("0", "false", "no"):
        return []
    try:
        from app.powerbi.tableau_data import stored_tableau_path
        tab = stored_tableau_path(settings, tenant_id, application_id, snapshot_id)
        if tab is not None:
            from app.powerbi.tableau_visuals import tableau_visuals
            return tableau_visuals(tab.read_bytes(), tab.name, tables, plan_measures)
        from app.powerbi.dxp_visuals import parse_visuals, resolve_visuals
        from app.powerbi.source_data import _store_path
        path = _store_path(settings, tenant_id, application_id, snapshot_id)
        if not path.exists():
            return []
        return resolve_visuals(parse_visuals(path.read_bytes()), tables)
    except Exception as exc:  # noqa: BLE001
        log.warning("Spotfire visuals were not converted: %s", exc)
        return []


def _build_sync(tenant_id, project_id, application_id, run_id, snapshot_id, classified) -> dict:
    settings = load_settings()
    from app.powerbi.tableau_data import stored_tableau_path
    is_tableau = stored_tableau_path(settings, tenant_id, application_id, snapshot_id) is not None
    items = [i for i, _, _ in classified if i.type in ("table", "calculation")]
    if is_tableau:   # inline referenced calculated fields and parameter values so each measure is self-contained
        from app.powerbi.tableau_prepare import prepare_items
        items = [i for i in prepare_items([i for i, _, _ in classified]) if i.type in ("table", "calculation")]
    names = [i.name for i in items if i.type == "table"]
    src = load_source_tables(settings, tenant_id, application_id, snapshot_id, names)
    from app.desktop import journey_def
    saved_defs, ignored = journey_def.usable_for_source(journey_def.load(tenant_id, application_id), src.tables)
    if ignored:
        log.warning("Run %s: %d saved journey definition(s) belong to a different workbook and were ignored: %s "
                    "(tables in this source: %s).", run_id, len(ignored), ", ".join(d.get("name", "?") for d in ignored),
                    ", ".join(src.tables) or "none")
    plan, measures = build_plan(settings, items, src, saved_defs or None)
    plan["journeyDefinitionsIgnored"] = [d.get("name") for d in ignored]
    plan["sourcePlatform"] = "tableau" if is_tableau else "spotfire"
    plan["visuals"] = _spotfire_visuals(settings, tenant_id, application_id, snapshot_id, src.tables,
                                        plan.get("measures"))
    for v in plan["visuals"]:
        if v["status"] != "CONVERTED":
            log.info("Spotfire visual '%s' (%s): %s %s", v.get("title"), v.get("spotfire_type"), v["status"],
                     " ".join(v.get("notes") or []))
    name = model_name(application_id, run_id)
    token = secrets.token_urlsafe(24)
    files = build_package(settings, run_id=run_id, name=name, tables=src.tables, measures=measures,
                          plan=plan, token=token, server_url=public_url(), tenant_id=tenant_id,
                          visuals=include_visuals())
    store.package_path(run_id).write_bytes(zip_files(files))
    store.write_json(run_id, "plan.json", plan)
    store.write_json(run_id, "meta.json", {"token": token, "modelName": name, "tenantId": tenant_id,
                                           "applicationId": application_id, "snapshotId": snapshot_id})
    meta = {"mode": "desktop", "modelName": name, "semanticModelId": f"desktop:{name}",
            "provenance": plan["provenance"], "rowCounts": plan["rowCounts"], "plan": plan,
            "refresh": {"status": "NotStarted"}}
    _save(tenant_id, application_id, run_id, PACKAGED, meta)
    # Write the Spotfire journey script into spotfire_outbox. It comes from the journey steps of this plan
    # (one entry per step and calculation, no expected value embedded). A failure here must never fail the build.
    try:
        from app.desktop import spotfire_sheet as SS
        if plan.get("sourcePlatform") != "tableau" and plan.get("journeySource") == "defined" and SS.plan_rows(plan):
            meta["spotfireScript"] = str(SS.write_script(run_id, application_id, plan).resolve())
        else:
            meta["spotfireScript"] = None
            log.info("Run %s: no defined journeys yet; the Spotfire script is written when they are saved.", run_id)
    except Exception as exc:  # noqa: BLE001
        meta["spotfireScript"] = None
        log.warning("Spotfire script was not written: %s", exc)
    return meta


async def _build(tenant_id, project_id, application_id, run_id, snapshot_id):
    if store.has_package(run_id) and load_meta(tenant_id, application_id, run_id):
        return "COMPLETED", (f"Desktop package already built for this run ({store.package_path(run_id).name}); "
                             "reusing it so uploaded Desktop results stay valid.")
    from app.services.pipeline_engine import _load_classifications
    classified = await _load_classifications(tenant_id, application_id, snapshot_id)
    try:
        meta = await asyncio.to_thread(_build_sync, tenant_id, project_id, application_id, run_id,
                                       snapshot_id, classified)
    except (ModelTooLarge, RuntimeError) as exc:
        return "FAILED", f"Desktop package build failed: {exc}"
    p = meta["plan"]
    return "COMPLETED", (f"Built Power BI Desktop package '{meta['modelName']}' "
                         f"({', '.join(f'{t}: {n} rows' for t, n in meta['rowCounts'].items())}; "
                         f"{len(p['measures'])} measures, {len(p['blocked'])} blocked, "
                         f"{sum(len(j['steps']) for j in p['journeys'])} journey steps, journeys "
                         f"{'written by you' if p.get('journeySource') == 'defined' else 'proposed automatically'}). "
                         f"{_src(p)} visuals built in the report: "
                         f"{sum(1 for v in p.get('visuals', []) if v['status'] in ('CONVERTED', 'PARTIAL'))} of "
                         f"{len(p.get('visuals', []))} (what was left out and why: assurebi/visual_conversion.txt "
                         f"in the package). "
                         f"Download: GET /v1/desktop/runs/{run_id}/package. "
                         + (f"Spotfire script: {meta['spotfireScript']}"
                            if meta.get("spotfireScript") else
                            ("No Spotfire script is needed for Tableau (Tableau values are computed from the source data)."
                             if p.get("sourcePlatform") == "tableau" else "No Spotfire script (no journey steps).")))


# -------------------------------------------------------------------- refresh
def _awaiting(run_id: str) -> str:
    return ("Waiting for Power BI Desktop. Download the package (GET /v1/desktop/runs/"
            f"{run_id}/package), open the .pbip, click Refresh, run the agent in the assurebi folder. "
            "Uploading its results continues this run.")


async def _refresh(tenant_id, application_id, run_id):
    if not store.has_package(run_id):
        return "BLOCKED", "No Desktop package for this run; Build did not succeed."
    if not store.has_results(run_id):
        return "BLOCKED", _awaiting(run_id)
    res = store.read_json(run_id, "results.json")
    r = res.get("refresh") or {}
    if r.get("status") != "Completed":
        return "FAILED", f"Power BI Desktop refresh did not complete: {r.get('error') or r.get('status')}"
    proof = "row counts verified against the package" if r.get("verified") else "NOT verified (older agent)"
    return "COMPLETED", (f"Desktop model refreshed ({r.get('by', 'user')}, {proof}); results captured "
                         f"{res.get('captured_at')} on port {res.get('port')}.")


def mark_results_received(tenant_id, application_id, run_id, payload: dict) -> None:
    meta = load_meta(tenant_id, application_id, run_id)
    if not meta:
        raise RuntimeError("No Desktop model is recorded for this run; build the package first.")
    r = payload.get("refresh") or {}
    meta["refresh"] = {"status": r.get("status", "Unknown"), "endTime": payload.get("captured_at"),
                       "by": r.get("by"), **({"error": r["error"]} if r.get("error") else {})}
    meta["desktop"] = {"port": payload.get("port"), "agentVersion": payload.get("agent_version")}
    _save(tenant_id, application_id, run_id, DEPLOYED, meta)


# -------------------------------------------------------------------- compare
def _compare_sync(tenant_id, application_id, snapshot_id, run_id, meta) -> list[dict]:
    settings = load_settings()
    plan = meta["plan"]
    payload = store.read_json(run_id, "results.json")
    src = load_source_tables(settings, tenant_id, application_id, snapshot_id, list(meta["rowCounts"]))
    index = build_column_index(src.tables)
    from app.desktop import run_oracle as RO
    ro = RO.load_effective(tenant_id, application_id, snapshot_id, plan)
    oracle, ometa = (None, {}) if ro is not None else R.load_oracle(settings, tenant_id, application_id, snapshot_id, plan)
    records = R.compare_metrics(settings, plan, src.tables, index, payload, oracle, ometa, ro)
    if ro is not None:
        RO.note_defects(tenant_id, application_id, snapshot_id, R.defects_from_records(records))
    return records


async def compare(tenant_id, application_id, run_id, snapshot_id, retest: bool):
    meta = load_meta(tenant_id, application_id, run_id)
    if not meta:
        return "BLOCKED", "No Desktop package for this run; Build did not succeed."
    if not store.has_results(run_id):
        return "BLOCKED", _awaiting(run_id)
    settings = load_settings()
    records = await asyncio.to_thread(_compare_sync, tenant_id, application_id, snapshot_id, run_id, meta)
    from app.desktop import persist
    c = await asyncio.to_thread(persist.persist_metrics, tenant_id, run_id, records, retest, settings.rel_tol_pct)
    from app.desktop import run_oracle as RO
    from app.powerbi.oracle_store import has_oracle
    rec = RO.load_raw(tenant_id, application_id, snapshot_id)
    three_way = bool(settings.oracle_file) or has_oracle(tenant_id, application_id, snapshot_id)
    choice = ((rec or {}).get("run_decision") or {}).get("choice")
    if choice == RO.BASELINE:
        mode = f"against the accepted {_src(meta['plan'])} baseline (no independent values)"
    elif choice == RO.VERIFY:
        mode = "with independent verification where reference values or formulas exist"
    elif three_way:
        mode = f"three-way ({_src(meta['plan'])} vs Power BI Desktop vs approved oracle)"
    else:
        mode = "parity-only (no run decision yet; matches are INCONCLUSIVE, never PASS)"
    label = "Retested" if retest else "Compared"
    return "COMPLETED", (f"{label} {c['total']} results using DAX executed in Power BI Desktop and the same "
                         f"expressions on the source rows, {mode}: {c['passed']} pass, {c['failed']} fail, "
                         f"{c['blocked']} blocked, {c['inconclusive']} inconclusive.")


# --------------------------------------------------------------------- replay
def _replay_sync(tenant_id, application_id, snapshot_id, run_id, meta) -> dict:
    settings = load_settings()
    plan = meta["plan"]
    payload = store.read_json(run_id, "results.json")
    src = load_source_tables(settings, tenant_id, application_id, snapshot_id, list(meta["rowCounts"]))
    index = build_column_index(src.tables)
    from app.desktop import run_oracle as RO
    ro = RO.load_effective(tenant_id, application_id, snapshot_id, plan)
    oracle, ometa = (None, {}) if ro is not None else R.load_oracle(settings, tenant_id, application_id, snapshot_id, plan)
    from app.desktop import journey_oracle as JO
    jo, jo_meta = JO.approved_lookup(tenant_id, application_id, snapshot_id)
    from app.desktop import spotfire_sheet as SS
    sheet = SS.load_values(run_id, plan)
    # Same rule for both platforms: an uploaded results file (Spotfire script output, or the Tableau results
    # template filled in from Tableau) supplies the source-side values; otherwise they are computed from the rows.
    result = R.replay_journeys(settings, run_id, plan, src.tables, index, payload, oracle, ometa, jo, jo_meta,
                               spotfire_sheet=sheet, require_results=SS.require_results(), ro=ro)
    if ro is not None:
        RO.note_defects(tenant_id, application_id, snapshot_id, R.journey_defects(result["steps"]))
    return result


async def _replay(tenant_id, project_id, application_id, run_id, snapshot_id):
    from app.powerbi.config import BACKEND_ROOT
    from app.services.pipeline_engine import generate_journeys_for_run
    meta = load_meta(tenant_id, application_id, run_id)
    if not meta:
        return "BLOCKED", "No Desktop package for this run; Build did not succeed."
    if not store.has_results(run_id):
        return "BLOCKED", _awaiting(run_id)
    result = await asyncio.to_thread(_replay_sync, tenant_id, application_id, snapshot_id, run_id, meta)
    out = BACKEND_ROOT / "journey_runner" / "generated" / run_id
    out.mkdir(parents=True, exist_ok=True)
    result_file = store.write_json(run_id, "journey_result.source.json", result)
    expected = {"run_id": run_id, "journey_id": result["journey_id"], "name": result["name"],
                "persona": result["persona"],
                "steps": [{"step_number": s["step_number"], "action_type": s.get("action_type"),
                           "requested_action": s.get("requested_action"), "role": s.get("role"),
                           "metrics": []} for s in result["steps"]]}
    (out / "journey_expected.json").write_text(json.dumps(expected, indent=2), encoding="utf-8")
    (out / "journey_config.json").write_text(json.dumps(
        {"report_url": "powerbi-desktop://local", "desktop_result_file": str(result_file)}, indent=2),
        encoding="utf-8")
    os.environ["ASSUREBI_JOURNEY_RUNNER_SCRIPT"] = str(BACKEND_ROOT / "journey_runner" / "desktop_journey_runner.py")
    os.environ["ASSUREBI_JOURNEY_CONFIG"] = str(out / "journey_config.json")
    os.environ["ASSUREBI_JOURNEY_EXPECTED"] = str(out / "journey_expected.json")
    persisted = await generate_journeys_for_run(run_id, project_id, application_id,
                                                tenant_id=tenant_id, snapshot_id=snapshot_id)
    import datetime as _dt
    store.write_json(run_id, "journeys_replayed.json", {"at": _dt.datetime.now(_dt.timezone.utc).isoformat()})
    v = result["verdict"]
    src = result.get("spotfire_value_sources") or {}
    where = (f" {_src(meta['plan'])} values: {src.get('results', 0)} from the {_src(meta['plan'])} results, {src.get('computed', 0)} computed "
             f"from the source data, {src.get('missing', 0)} missing.") if src else ""
    return "COMPLETED", (f"Replayed {len(result['steps'])} journey steps as DAX under filter context in Power BI "
                         f"Desktop: {v.get('passed_steps', 0)} pass, {v.get('failed_steps', 0)} fail, "
                         f"{v.get('blocked_steps', 0)} blocked, {v.get('inconclusive_steps', 0)} inconclusive."
                         f"{where} Slicer and visual rendering are not exercised in this mode.")


# ------------------------------------------------------------------- dispatch
async def run_stage(stage_key, tenant_id, run_id, project_id, application_id, snapshot_id):
    try:
        if stage_key == "build":
            return await _build(tenant_id, project_id, application_id, run_id, snapshot_id)
        if stage_key == "refresh":
            return await _refresh(tenant_id, application_id, run_id)
        if stage_key in ("compare", "retest"):
            return await compare(tenant_id, application_id, run_id, snapshot_id, stage_key == "retest")
        return await _replay(tenant_id, project_id, application_id, run_id, snapshot_id)
    except Exception as exc:  # noqa: BLE001
        log.exception("Desktop stage %s failed", stage_key)
        return "FAILED", f"Desktop {stage_key} stage failed: {exc}"