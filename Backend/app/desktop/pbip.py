"""Power BI Project (PBIP) writer: TMDL semantic model + PBIR report + AssureBI bundle.

Layout produced (folder zipped for download):

  <Name>.pbip
  <Name>.SemanticModel/  definition.pbism, definition/{database,model}.tmdl, definition/tables/*.tmdl
  <Name>.Report/         definition.pbir, definition/... (PBIR)
  assurebi/              config.json, validation_queries.json, journeys.json, assurebi_agent.py (+ .exe if built), run_agent.bat, README.txt
  run_assurebi.bat / .ps1   one-click: open Desktop, refresh, run, upload
  README_FIRST.txt

Row data is embedded in each table's Power Query (M) partition (same technique as
Approach B), so a Refresh in Desktop needs no data source, driver or credentials.
"""
from __future__ import annotations

import io
import json
import re
import uuid
import zipfile
from pathlib import Path
from typing import Any

import pandas as pd

from app.powerbi.model_builder import MeasureDef, ModelTooLarge, _col_type, _m_expression
from app.powerbi.report_builder import build_report_files
from app.powerbi.config import Settings
from app.desktop.settings import kpi_cards_mode

AGENT_SRC = Path(__file__).parent / "agent_src"
TAB = "\t"


def q(name: str) -> str:
    """TMDL object name, always single-quoted."""
    return "'" + str(name).replace("'", "''") + "'"


def safe_file(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._ -]", "_", name).strip() or "table"


def table_tmdl(settings: Settings, tname: str, df: pd.DataFrame, measures: list[MeasureDef]) -> str:
    if len(df) > settings.max_embed_rows:
        raise ModelTooLarge(f"Table '{tname}' has {len(df)} rows; limit for embedded loading is "
                            f"{settings.max_embed_rows} (ASSUREBI_MAX_EMBED_ROWS).")
    kinds = [_col_type(df[c]) for c in df.columns]
    out = [f"table {q(tname)}", ""]
    for m in measures:
        if m.table == tname:
            out += [f"{TAB}measure {q(m.name)} = {m.dax}", f"{TAB}{TAB}formatString: #,0.00", ""]
    for c, k in zip(df.columns, kinds):
        out += [f"{TAB}column {q(c)}", f"{TAB}{TAB}dataType: {k[0]}",
                f"{TAB}{TAB}sourceColumn: {c}", f"{TAB}{TAB}summarizeBy: none", ""]
    out += [f"{TAB}partition {q(tname)} = m", f"{TAB}{TAB}mode: import", f"{TAB}{TAB}source ="]
    out += [f"{TAB * 4}{line}" for line in _m_expression(df, kinds)]
    out.append("")
    return "\n".join(out)


def model_files(settings: Settings, name: str, tables: dict[str, pd.DataFrame],
                measures: list[MeasureDef]) -> dict[str, str]:
    base = f"{name}.SemanticModel"
    files = {
        f"{base}/definition.pbism": json.dumps({
            "$schema": "https://developer.microsoft.com/json-schemas/fabric/item/semanticModel/definitionProperties/1.0.0/schema.json",
            "version": "4.0", "settings": {}}, indent=2),
        f"{base}/definition/database.tmdl": "database\n\tcompatibilityLevel: 1567\n",
        f"{base}/definition/model.tmdl": "\n".join(
            ["model Model", f"{TAB}culture: en-US", f"{TAB}defaultPowerBIDataSourceVersion: powerBI_V3",
             f"{TAB}discourageImplicitMeasures", ""] + [f"ref table {q(t)}" for t in tables] + [""]),
    }
    used: set[str] = set()
    for t, df in tables.items():
        fn = safe_file(t)
        while fn.lower() in used:
            fn += "_"
        used.add(fn.lower())
        files[f"{base}/definition/tables/{fn}.tmdl"] = table_tmdl(settings, t, df, measures)
    return files


def report_files(name: str, plan_measures: list[dict], visuals: bool,
                 spotfire_visuals: list[dict] | None = None) -> dict[str, str]:
    base = f"{name}.Report"
    parts = build_report_files("local", plan_measures if visuals else [],
                               spotfire_visuals if visuals else None, kpi_cards_mode())
    out = {f"{base}/{p}": c for p, c in parts.items() if p != "definition.pbir"}
    out[f"{base}/definition.pbir"] = json.dumps({
        "$schema": "https://developer.microsoft.com/json-schemas/fabric/item/report/definitionProperties/2.0.0/schema.json",
        "version": "4.0",
        "datasetReference": {"byPath": {"path": f"../{name}.SemanticModel"}}}, indent=2)
    return out


def bundle_files(run_id: str, name: str, plan: dict, token: str, server_url: str, tenant_id: str) -> dict[str, Any]:
    cfg = {"schema": "assurebi.desktop.config/1", "run_id": run_id, "model_name": name,
           "server_url": server_url, "tenant_id": tenant_id, "agent_token": token,
           "upload_path": f"/v1/desktop/runs/{run_id}/results"}
    queries = [{"name": q_["name"], "kind": q_["kind"], "dax": q_["dax"], "table": q_["table"],
                "measure": q_.get("measure"),
                "expected_rows": (plan.get("rowCounts") or {}).get(q_["table"]) if q_["kind"] == "table_rows" else None}
               for q_ in plan["queries"]]
    journeys = [{"id": j["id"], "name": j["name"],
                 "steps": [{"step_number": s["step_number"], "requested_action": s["requested_action"],
                            "dax": s["dax"], "measures": [m["measure"] for m in s["measures"]]}
                           for s in j["steps"]]} for j in plan.get("journeys", [])]
    files = {
        "assurebi/config.json": json.dumps(cfg, indent=2),
        "assurebi/validation_queries.json": json.dumps({"queries": queries}, indent=2),
        "assurebi/journeys.json": json.dumps({"journeys": journeys}, indent=2),
        "assurebi/assurebi_agent.py": (AGENT_SRC / "assurebi_agent.py").read_text(encoding="utf-8"),
        "assurebi/run_agent.bat": (AGENT_SRC / "run_agent.bat").read_text(encoding="utf-8").replace("\n", "\r\n"),
        "assurebi/README.txt": (AGENT_SRC / "AGENT_README.txt").read_text(encoding="utf-8"),
        "run_assurebi.ps1": (AGENT_SRC / "run_assurebi.ps1").read_text(encoding="utf-8-sig").replace("\n", "\r\n"),
        "run_assurebi.bat": (AGENT_SRC / "run_assurebi.bat").read_text(encoding="utf-8").replace("\n", "\r\n"),
        "README_FIRST.txt": (AGENT_SRC / "README_FIRST.txt").read_text(encoding="utf-8").replace("@NAME@", name),
    }
    if plan.get("visuals") is not None:
        if plan.get("sourcePlatform") == "tableau":
            from app.powerbi.tableau_visuals import conversion_report
        else:
            from app.powerbi.dxp_visuals import conversion_report
        files["assurebi/visual_conversion.txt"] = conversion_report(plan.get("visuals") or [])
    exe = AGENT_SRC / "assurebi_agent.exe"        # optional: built once with agent_src/build_exe.ps1
    if exe.exists():
        files["assurebi/assurebi_agent.exe"] = exe.read_bytes()
    return files


def build_package(settings: Settings, *, run_id: str, name: str, tables: dict[str, pd.DataFrame],
                  measures: list[MeasureDef], plan: dict, token: str, server_url: str,
                  tenant_id: str, visuals: bool = True) -> dict[str, Any]:
    files: dict[str, Any] = {}
    used_tables = {m.table for m in measures} | set(tables)
    files.update(model_files(settings, name, {t: tables[t] for t in tables if t in used_tables}, measures))
    files.update(report_files(name, plan["measures"], visuals, plan.get("visuals")))
    files[f"{name}.pbip"] = json.dumps({
        "version": "1.0", "artifacts": [{"report": {"path": f"{name}.Report"}}],
        "settings": {"enableAutoRecovery": True}}, indent=2)
    files[f"{name}.SemanticModel/.platform"] = json.dumps({
        "$schema": "https://developer.microsoft.com/json-schemas/fabric/gitIntegration/platformProperties/2.0.0/schema.json",
        "metadata": {"type": "SemanticModel", "displayName": name},
        "config": {"version": "2.0", "logicalId": str(uuid.uuid4())}}, indent=2)
    files[f"{name}.Report/.platform"] = json.dumps({
        "$schema": "https://developer.microsoft.com/json-schemas/fabric/gitIntegration/platformProperties/2.0.0/schema.json",
        "metadata": {"type": "Report", "displayName": name},
        "config": {"version": "2.0", "logicalId": str(uuid.uuid4())}}, indent=2)
    files[".gitignore"] = "**/.pbi/localSettings.json\n**/.pbi/cache.abf\n"
    files.update(bundle_files(run_id, name, plan, token, server_url, tenant_id))
    return files


def zip_files(files: dict[str, Any]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for path, content in files.items():
            z.writestr(path, content.encode("utf-8") if isinstance(content, str) else content)
    return buf.getvalue()
