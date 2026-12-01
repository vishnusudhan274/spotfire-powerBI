"""Keep the Power BI measures of a run in line with the run oracle.

When the owner chooses "Correct it" for a legacy defect, the corrected business formula becomes the
expected value. Power BI must then calculate the same thing, so this module:

  1. translates the corrected formula to DAX (powerbi.translator.translate, same rules as Build),
  2. replaces that one measure line inside the package's semantic-model .tmdl file,
  3. updates plan.json and the plan kept in the database (the Spotfire `expression` is NOT touched:
     the Spotfire side keeps using the original expression),
  4. removes the old Power BI results, so the run is "pending" again,
  5. bumps the run revision. The watcher (watch_assurebi.ps1) treats a new revision as a new job:
     it downloads the package again, refreshes Desktop, runs the queries and uploads the results.
     The run then continues by itself and compares everything again.

It is idempotent. It works out what every measure SHOULD be (corrected formula, or the original
translation when there is no active correction) and only does anything when that differs from what
the package has now. Undoing a correction therefore restores the original measure the same way.
"""
from __future__ import annotations

import datetime as dt
import json
import zipfile
from typing import Any

from app.desktop import journey_apply as JA
from app.desktop import store
from app.desktop.pbip import TAB, q
from app.desktop.settings import load_settings
from app.powerbi.source_data import load_source_tables
from app.powerbi.translator import Unsupported, build_column_index, translate

# Power BI dependent files only. Spotfire values (spotfire_ingested.json) are not affected by a DAX change.
_RESET = ("results.json", "journey_result.source.json", JA.REPLAYED)


def _wanted_dax(measure: dict, kpi: dict, tables: dict, index) -> str:
    """The DAX this measure should have: the corrected formula when the correction is active, else the original."""
    original = measure.get("originalDax", measure["dax"])
    formula = str(kpi.get("formula") or "").strip()
    if kpi.get("corrected") and kpi.get("source") == "FORMULA" and formula:
        tr = translate(formula, tables, index)
        if tr.table != measure["table"]:
            raise Unsupported(f"The corrected formula for '{measure['itemName']}' uses table '{tr.table}', but the "
                              f"measure lives in '{measure['table']}'. Use columns of the same table.")
        return tr.dax
    return original


def _rewrite_measures(run_id: str, changes: list[tuple[dict, str]]) -> None:
    """Replace `measure '<name>' = <old dax>` with the new DAX inside package.zip (exactly one hit per measure)."""
    pkg = store.package_path(run_id)
    if not pkg.exists():
        raise RuntimeError("The Power BI package of this run is missing; build the run again.")
    with zipfile.ZipFile(pkg) as zin:
        items = {i.filename: zin.read(i.filename) for i in zin.infolist()}
        infos = {i.filename: i for i in zin.infolist()}
    tmdl = [n for n in items if "/definition/tables/" in n and n.endswith(".tmdl")]
    for m, new_dax in changes:
        old_line = f"{TAB}measure {q(m['measure'])} = {m['dax']}"
        new_line = f"{TAB}measure {q(m['measure'])} = {new_dax}"
        hits = [n for n in tmdl if old_line in items[n].decode("utf-8")]
        if len(hits) != 1:
            raise RuntimeError(f"The measure '{m['measure']}' was not found (once) in the package, so it could not "
                               "be replaced. Build the run again.")
        items[hits[0]] = items[hits[0]].decode("utf-8").replace(old_line, new_line, 1).encode("utf-8")
    tmp = pkg.with_suffix(".tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
        for name, data in items.items():
            zout.writestr(infos[name], data)
    tmp.replace(pkg)


def sync_corrections(tenant_id: str, application_id: str, run_id: str, snapshot_id: str, meta: dict) -> dict[str, Any]:
    """Returns {"changed": [measure names], "queued": bool, "revision": n}. Nothing happens when nothing differs.

    Raises Unsupported (formula cannot be a Power BI measure) or RuntimeError (package problem). Every check runs
    before anything is changed.
    """
    from app.desktop import run_oracle as RO
    from app.desktop import stages

    plan = store.read_json(run_id, "plan.json")
    if plan is None:
        return {"changed": [], "queued": False}
    rec = RO.load_raw(tenant_id, application_id, snapshot_id) or {}
    kpis = rec.get("kpis") or {}

    src = load_source_tables(load_settings(), tenant_id, application_id, snapshot_id, list(meta["rowCounts"]))
    index = build_column_index(src.tables)

    changes: list[tuple[dict, str]] = []
    for m in plan["measures"]:
        want = _wanted_dax(m, kpis.get(m["itemId"]) or {}, src.tables, index)
        if want != m["dax"]:
            changes.append((m, want))
    if not changes:
        return {"changed": [], "queued": False}

    _rewrite_measures(run_id, changes)                       # may raise: nothing else has been touched yet

    for m, want in changes:
        m.setdefault("originalDax", m["dax"])                # remembered so a correction can be undone
        m["dax"] = want
        if want == m["originalDax"]:
            m.pop("originalDax", None)
            m.pop("correctedExpression", None)
        else:
            m["correctedExpression"] = str((kpis.get(m["itemId"]) or {}).get("formula") or "").strip()
    store.write_json(run_id, "plan.json", plan)
    fresh = stages.load_meta(tenant_id, application_id, run_id)
    if fresh:
        fresh["plan"] = plan
        fresh["refresh"] = {"status": "NotStarted"}
        stages._save(tenant_id, application_id, run_id, stages.PACKAGED, fresh)

    run_path = store.run_dir(run_id)
    for name in _RESET:
        (run_path / name).unlink(missing_ok=True)
    saved = store.read_json(run_id, JA.SAVED) or {}
    rev = JA.revision(run_id) + 1
    saved.update(revision=rev, at=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                 reason="measure correction")
    store.write_json(run_id, JA.SAVED, saved)
    return {"changed": [m["measure"] for m, _ in changes], "queued": True, "revision": rev}