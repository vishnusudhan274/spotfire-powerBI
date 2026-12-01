"""Tableau workbook (.twb / .twbx) metadata extractor + raw-file store.

Returns the same canonical item dicts as the Spotfire extract_dxp_metadata
(id, name, type, subType, sourceContainer, sourceLocator, persistedObjectId,
expressionOrCode, complexityScore, upstream/downstream deps, notes).

`type` uses the same lowercase ObjectType values as the rest of the app:
  table | calculation | script | visual | parameter
  (script = Tableau table calculations and custom SQL)
`subType` carries the Tableau detail (rules in rules/tableau_catalog.py key on it).
"""
from __future__ import annotations

import hashlib
import io
import re
import xml.etree.ElementTree as ET
import zipfile
from typing import Any

_LOD_RE = re.compile(r"\{\s*(FIXED|INCLUDE|EXCLUDE)\b", re.I)
_TABLE_CALC_RE = re.compile(
    r"\b(RUNNING_\w+|WINDOW_\w+|RANK\w*|LOOKUP|INDEX|FIRST|LAST|SIZE|TOTAL|PREVIOUS_VALUE)\s*\(", re.I)
_FIELD_REF_RE = re.compile(r"\[([^\]]+)\]")
_AGG_RE = re.compile(r"\b(SUM|AVG|MIN|MAX|COUNT|COUNTD|MEDIAN)\s*\(", re.I)

ST_TABLE = "Tableau Data Source"
ST_AGG = "Tableau Aggregate"
ST_ROW = "Tableau Row-Level"
ST_LOD = "Tableau LOD {}"            # FIXED / INCLUDE / EXCLUDE
ST_TABLECALC = "Tableau Table Calc"
ST_PARAMCALC = "Tableau Parameter-Driven"
ST_SQL = "Tableau Custom SQL"
ST_PARAM = "Tableau Parameter ({})"   # range / list / any
ST_SHEET = "Tableau Worksheet ({})"   # mark class
ST_DASH = "Tableau Dashboard"
ST_COLUMN = "Tableau Column ({})"        # data type
ST_JOIN = "Tableau Join ({})"            # inner / left / right / full
ST_REL = "Tableau Relationship"
ST_FILTER = "Tableau Filter ({})"        # categorical / range / relative date / top N / condition / context
ST_ACTION = "Tableau Action ({})"        # filter / highlight / url / other
ST_GROUP = "Tableau Group"
ST_BIN = "Tableau Bin"
ST_SET = "Tableau Set"
ST_CONN = "Tableau Connection ({})"     # connection class: textscan, excel-direct, hyper, sqlserver, ...


class TableauExtractError(ValueError):
    pass


def _sid(prefix: str, *parts: str) -> str:
    h = hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:12]
    return f"{prefix}-{h}"


def _item(*, prefix, name, kind, subtype, filename, locator, pid=None, expr=None,
          container="workbook.twb", score=2, notes=None, upstream=None) -> dict[str, Any]:
    up = sorted(set(upstream or []))
    return {
        "id": _sid(prefix, filename, pid or locator, kind),
        "name": name, "type": kind, "subType": subtype,
        "sourceContainer": container, "sourceLocator": locator,
        "persistedObjectId": pid, "expressionOrCode": expr,
        "complexityScore": score,
        "upstreamCount": len(up), "downstreamCount": 0,
        "upstreamDependencies": up, "downstreamDependencies": [],
        "notes": notes,
    }


def _tbl_id(filename: str, ds_name: str, table: str) -> str:
    """The id _item() gives a table, so columns and joins can point at it directly."""
    return _sid("tbl", filename, f"{ds_name}:{table}", "table")


def _clean(name: str) -> str:
    return (name or "").strip().strip("[]")


def _filter_kind(f: ET.Element) -> str:
    cls = f.get("class") or ""
    if f.get("context") == "true" or f.get("context-filter") == "true":
        return "context"
    funcs = {g.get("function") for g in f.iter("groupfilter")}
    if funcs & {"end", "order", "top"} or any(g.get("count") for g in f.iter("groupfilter")):
        return "top N"
    if cls == "relative-date":
        return "relative date"
    if cls == "quantitative":
        return "range"
    if cls == "categorical":
        return "condition" if funcs & {"filter", "level-members"} and not funcs & {"member", "union"} else "categorical"
    return cls or "other"


def _read_twb(file_bytes: bytes, filename: str) -> tuple[bytes, str]:
    low = filename.lower()
    if low.endswith(".twb"):
        return file_bytes, filename
    if low.endswith(".twbx"):
        try:
            with zipfile.ZipFile(io.BytesIO(file_bytes)) as z:
                names = [n for n in z.namelist() if n.lower().endswith(".twb")]
                if not names:
                    raise TableauExtractError("The .twbx package contains no .twb workbook.")
                return z.read(names[0]), names[0]
        except zipfile.BadZipFile as exc:
            raise TableauExtractError("The uploaded .twbx is not a valid zip package.") from exc
    raise TableauExtractError("Expected a Tableau .twb or .twbx file.")


def classify_formula(formula: str) -> tuple[str, str, int]:
    """-> (type, subType, complexity)"""
    m = _LOD_RE.search(formula)
    if m:
        lod = m.group(1).upper()
        return "calculation", ST_LOD.format(lod), 3 if lod == "FIXED" else 4
    if _TABLE_CALC_RE.search(formula):
        return "script", ST_TABLECALC, 5
    if re.search(r"\[Parameters\]\.", formula):
        return "calculation", ST_PARAMCALC, 3
    if _AGG_RE.search(formula):
        return "calculation", ST_AGG, 1 if len(formula) < 40 else 2
    return "calculation", ST_ROW, 2


def table_name_from_relation(name: str) -> str:
    """'orders.csv' -> 'orders'; 'Orders$' (Excel sheet) -> 'Orders'."""
    n = (name or "").strip().rstrip("$")
    return re.sub(r"\.(csv|txt|xlsx|xls|hyper)$", "", n, flags=re.I) or name


def extract_twb_metadata(file_bytes: bytes, filename: str) -> list[dict[str, Any]]:
    xml_bytes, container = _read_twb(file_bytes, filename)
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise TableauExtractError(f"Workbook XML could not be parsed: {exc}") from exc

    items: list[dict[str, Any]] = []
    calc_names: dict[str, str] = {}

    param_names: dict[str, str] = {}
    for col in root.iter("column"):
        if col.find("calculation") is not None and col.get("param-domain-type") is None:
            disp = col.get("caption") or col.get("name", "").strip("[]")
            calc_names[col.get("name", "").strip("[]")] = disp
            calc_names[disp] = disp
        elif col.get("param-domain-type") is not None:
            param_names[col.get("name", "").strip("[]")] = col.get("caption") or col.get("name", "").strip("[]")

    def humanize(formula: str) -> str:
        """Real workbooks reference other calculations and parameters by internal name ([Calculation_123],
        [Parameters].[Parameter 1]); show the captions the author sees, so formulas read and resolve by name."""
        formula = re.sub(r"\[Parameters\]\.\[([^\]]+)\]",
                         lambda m: f"[Parameters].[{param_names.get(m.group(1), m.group(1))}]", formula)
        return re.sub(r"(?<!\.)\[([^\]]+)\]",
                      lambda m: f"[{calc_names[m.group(1)]}]" if m.group(1) in calc_names else m.group(0), formula)

    seen_tables: set[str] = set()
    for ds in root.findall("./datasources/datasource"):
        ds_name = ds.get("name", "")
        caption = ds.get("caption") or ds_name
        is_params = ds_name == "Parameters" or ds.get("hasconnection") == "false"

        if not is_params:
            conns = [c for c in ds.iter("connection") if c.get("class") not in (None, "federated")]
            conn_desc = ", ".join(sorted({f"{c.get('class')}:{c.get('filename') or c.get('dbname') or c.get('server') or ''}"
                                          for c in conns})) or "n/a"
            n_cols = len([c for c in ds.findall("column") if c.find("calculation") is None])
            rels = [r for r in ds.iter("relation") if r.get("type") == "table" and r.get("name")]
            tnames = [table_name_from_relation(r.get("name")) for r in rels] or [caption]
            for tn in tnames:
                key = f"{ds_name}:{tn}".lower()
                if key in seen_tables:
                    continue
                seen_tables.add(key)
                items.append(_item(prefix="tbl", name=tn, kind="table", subtype=ST_TABLE,
                                   filename=filename, locator=f"datasource[{ds_name}]/table[{tn}]",
                                   pid=f"{ds_name}:{tn}", container=container, score=2,
                                   notes=f"Tableau data source '{caption}'; connection {conn_desc}; "
                                         f"{n_cols} physical columns"))
            tbl_by_name = {tn.lower(): _tbl_id(filename, ds_name, tn) for tn in tnames}
            first_tbl = tnames[0]
            cols_seen: set[tuple[str, str]] = set()

            def add_column(tn: str, cname: str, dtype: str, role: str, remote: str = "") -> None:
                key = (tn.lower(), cname.lower())
                if key in cols_seen or not cname or cname.startswith("__tableau_internal"):
                    return
                cols_seen.add(key)
                tn_ = tn if tn.lower() in tbl_by_name else first_tbl
                items.append(_item(prefix="col", name=cname, kind="column",
                                   subtype=ST_COLUMN.format(dtype or "unknown"), filename=filename,
                                   locator=f"datasource[{ds_name}]/table[{tn_}]/column[{cname}]",
                                   pid=f"{ds_name}:{tn_}:{cname}", container=tn_, score=1,
                                   notes=f"Table {tn_}; data type {dtype or 'unknown'}; role {role or 'unknown'}"
                                         + (f"; source column {remote}" if remote and remote != cname else ""),
                                   upstream={f"id:{tbl_by_name.get(tn_.lower(), '')}"}))

            for mr in ds.iter("metadata-record"):
                if mr.get("class") == "column":
                    add_column(table_name_from_relation(_clean(mr.findtext("parent-name") or "")),
                               _clean(mr.findtext("local-name") or mr.findtext("remote-name") or ""),
                               mr.findtext("local-type") or "", "", _clean(mr.findtext("remote-name") or ""))
            for col in ds.findall("column"):
                if col.find("calculation") is None and col.get("param-domain-type") is None:
                    add_column(first_tbl, _clean(col.get("caption") or col.get("name")), col.get("datatype") or "",
                               col.get("role") or "")

            for c in conns:
                cls = c.get("class") or "unknown"
                target = c.get("filename") or c.get("dbname") or c.get("server") or ""
                key = f"{ds_name}:{cls}:{target}".lower()
                if key in seen_tables:
                    continue
                seen_tables.add(key)
                live = cls not in ("textscan", "excel-direct", "hyper", "dataengine", "ogr", "sqlproxy") or \
                    c.get("server") is not None
                extract = any(e.get("enabled") == "true" for e in ds.iter("extract"))
                items.append(_item(prefix="cnx", name=f"{cls}: {target or ds_name}", kind="data_connection",
                                   subtype=ST_CONN.format(cls), filename=filename,
                                   locator=f"datasource[{ds_name}]/connection[{cls}]", pid=key,
                                   container=container, score=3 if live else 2,
                                   notes=("Live database connection" if live and not extract else
                                          "Tableau extract" if extract else "File connection")
                                         + (f"; server {c.get('server')}" if c.get("server") else "")
                                         + (f"; database {c.get('dbname')}" if c.get("dbname") else "")))

            for j in ds.iter("relation"):
                if j.get("type") != "join":
                    continue
                kind_ = j.get("join") or "inner"
                ops = [e.get("op", "") for e in j.iter("expression") if e.get("op", "").startswith("[")]
                tabs = []
                for o in ops:
                    t_ = table_name_from_relation(_clean(o.split("].[")[0]))
                    if t_ and t_ not in tabs:
                        tabs.append(t_)
                label = " - ".join(f"[{o.split('].[')[-1].strip('[]')}]" if "].[" in o else o for o in ops[:2])
                items.append(_item(prefix="jn", name=f"{kind_} join: {' / '.join(tabs) or ds_name}",
                                   kind="relationship", subtype=ST_JOIN.format(kind_), filename=filename,
                                   locator=f"datasource[{ds_name}]/join[{len(items)}]",
                                   pid=f"{ds_name}:join:{'|'.join(ops)}", container=container, score=3,
                                   expr=label or None,
                                   notes=f"Join type {kind_}; tables {', '.join(tabs) or 'n/a'}",
                                   upstream={f"id:{tbl_by_name[t_.lower()]}" for t_ in tabs if t_.lower() in tbl_by_name}))

            for rel in ds.iter("relation"):
                if rel.get("type") == "text" and (rel.text or "").strip():
                    items.append(_item(prefix="sql", name=f"Custom SQL: {rel.get('name', 'query')}",
                                       kind="script", subtype=ST_SQL, filename=filename,
                                       locator=f"datasource[{ds_name}]/relation", pid=f"{ds_name}:sql",
                                       expr=(rel.text or "").strip(), container=container, score=3))

        for g in ds.findall("group"):
            if g.get("name", "").startswith("[") and g.find("groupfilter") is not None and \
                    g.get("name", "").lower().find("(copy)") < 0 and g.get("hidden") != "true" and \
                    g.get("name", "").strip("[]").lower() not in ("measure names",):
                gname = g.get("caption") or _clean(g.get("name"))
                items.append(_item(prefix="set", name=gname, kind="calculation", subtype=ST_SET,
                                   filename=filename, locator=f"datasource[{ds_name}]/group{g.get('name')}",
                                   pid=f"{ds_name}:set:{g.get('name')}", container=container, score=3,
                                   notes="Tableau set / group definition (membership rule)."))
        for col in ds.findall("column"):
            calc = col.find("calculation")
            if calc is None:
                continue
            internal = col.get("name", "")
            disp = col.get("caption") or internal.strip("[]")
            formula = calc.get("formula", "")
            ccls = calc.get("class") or "tableau"
            if ccls in ("categorical-bin", "bin"):
                bsize = col.find("calculation").get("size") or ""
                members = [m.get("value", "") for m in col.iter("bin")][:20]
                items.append(_item(prefix="calc", name=disp, kind="calculation",
                                   subtype=ST_GROUP if ccls == "categorical-bin" else ST_BIN, filename=filename,
                                   locator=f"datasource[{ds_name}]/column{internal}", pid=internal,
                                   container=container, score=3,
                                   notes=("Group of members" if ccls == "categorical-bin" else f"Bin size {bsize or 'n/a'}")
                                         + f" on {_clean(calc.get('column') or '') or 'a field'}"))
                continue
            if col.get("param-domain-type") is not None:
                rng = col.find("range")
                members = [m.get("value", "").strip('"') for m in col.findall("./members/member")]
                if rng is not None:
                    dom_kind, dom = "range", f"range {rng.get('min')}..{rng.get('max')}"
                elif members:
                    dom_kind, dom = "list", f"list [{', '.join(members)}]"
                else:
                    dom_kind, dom = "any", col.get("param-domain-type")
                items.append(_item(prefix="prm", name=disp, kind="parameter",
                                   subtype=ST_PARAM.format(dom_kind), filename=filename,
                                   locator=f"parameter{internal}", pid=internal, expr=formula,
                                   container=container, score=2,
                                   notes=f"Domain: {dom}; datatype {col.get('datatype')}; current value {col.get('value')}"))
                continue
            kind, sub, score = classify_formula(formula)
            formula = humanize(formula)
            refs = {calc_names[r] for r in _FIELD_REF_RE.findall(formula)
                    if r in calc_names and calc_names[r] != disp}
            items.append(_item(prefix="calc", name=disp, kind=kind, subtype=sub, filename=filename,
                               locator=f"datasource[{ds_name}]/column{internal}", pid=internal,
                               expr=formula, container=container, score=score, upstream=refs))

    for ws in root.findall("./worksheets/worksheet"):
        name = ws.get("name", "Sheet")
        marks = [m.get("class") for m in ws.iter("mark") if m.get("class")]
        fields = sorted({ci.get("column", "").strip("[]") for ci in ws.iter("column-instance")})
        filters = [f.get("column", "") for f in ws.iter("filter")]
        f_names: set[str] = set()
        for f in ws.iterfind("./table/view/filter"):
            fcol = _clean((f.get("column") or "").split("].[")[-1])
            fcol = re.sub(r"^(?:[a-z]+:)", "", fcol)
            fcol = re.sub(r":[a-z]{2}$", "", fcol)
            fk = _filter_kind(f)
            fname = f"{name}: {calc_names.get(fcol, fcol)}"
            f_names.add(fname)
            items.append(_item(prefix="flt", name=fname, kind="filter", subtype=ST_FILTER.format(fk),
                               filename=filename, locator=f"worksheet[{name}]/filter[{fcol}]",
                               pid=f"ws:{name}:filter:{f.get('column')}", container=container,
                               score=2 if fk in ("categorical", "range") else 3,
                               notes=f"Worksheet '{name}' filter on {calc_names.get(fcol, fcol)} ({fk})",
                               upstream={calc_names[fcol]} if fcol in calc_names else None))
        items.append(_item(prefix="ws", name=name, kind="visual",
                           subtype=ST_SHEET.format(marks[0] if marks else "Automatic"),
                           filename=filename, locator=f"worksheet[{name}]", pid=f"ws:{name}",
                           container=container, score=2 + (1 if filters else 0),
                           notes=f"Fields: {', '.join(fields) or 'none'}; filters: {len(filters)}",
                           upstream={calc_names[f] for f in fields if f in calc_names} | f_names))

    for db in root.findall("./dashboards/dashboard"):
        name = db.get("name", "Dashboard")
        zones = [z.get("name") for z in db.iter("zone") if z.get("name") and z.get("type-v2") != "filter"]
        filter_zones = [z.get("param") for z in db.iter("zone") if z.get("type-v2") == "filter"]
        items.append(_item(prefix="db", name=name, kind="visual", subtype=ST_DASH, filename=filename,
                           locator=f"dashboard[{name}]", pid=f"db:{name}", container=container,
                           score=3, notes=f"Sheets: {', '.join(zones)}; quick filters: {len(filter_zones)}",
                           upstream=set(zones)))
    for ac in root.iter("action"):
        cmd = (ac.find("command").get("command") if ac.find("command") is not None else "") or ""
        kind_ = ("filter" if "filter" in cmd else "highlight" if "brush" in cmd else
                 "url" if "url" in cmd else "other")
        aname = ac.get("caption") or ac.get("name") or "Action"
        src = ac.find("source")
        items.append(_item(prefix="act", name=aname, kind="action", subtype=ST_ACTION.format(kind_),
                           filename=filename, locator=f"action[{aname}]", pid=f"action:{ac.get('name') or aname}",
                           container=container, score=3,
                           notes=f"Dashboard action ({kind_}); source " +
                                 (src.get("worksheet") or src.get("dashboard") or "n/a" if src is not None else "n/a")))
    return _resolve_dependencies(items)


def _resolve_dependencies(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Dependencies are persisted as object IDs (not names): turn the collected names into the IDs of the
    items they refer to, fill the counts and the reverse (downstream) side. Unknown names are dropped."""
    calc_by_name = {i["name"]: i["id"] for i in items if i["type"] in ("calculation", "script")}
    filter_by_name = {i["name"]: i["id"] for i in items if i["type"] == "filter"}
    sheet_by_name = {i["name"]: i["id"] for i in items
                     if i["type"] == "visual" and i["subType"].startswith("Tableau Worksheet")}
    by_id = {i["id"]: i for i in items}
    for it in items:
        names = it["upstreamDependencies"]
        lookup = sheet_by_name if it["subType"] == ST_DASH else {**calc_by_name, **filter_by_name}
        ids = {lookup[n] for n in names if n in lookup and lookup[n] != it["id"]}
        ids |= {n[3:] for n in names if n.startswith("id:") and n[3:] in by_id and n[3:] != it["id"]}
        ids = sorted(ids)
        it["upstreamDependencies"] = ids
        it["upstreamCount"] = len(ids)
    for it in items:
        for up in it["upstreamDependencies"]:
            by_id[up]["downstreamDependencies"].append(it["id"])
    for it in items:
        it["downstreamDependencies"] = sorted(set(it["downstreamDependencies"]))
        it["downstreamCount"] = len(it["downstreamDependencies"])
    return items


def store_source_tableau_default(file_bytes: bytes, filename: str, tenant_id: str,
                                 application_id: str, snapshot_id: str):
    """Keep the uploaded workbook (same folder layout as the Spotfire DXP store) so later
    stages (Power BI model build, parity) can read its data. Returns the stored Path."""
    import os
    from pathlib import Path
    from app.powerbi.config import BACKEND_ROOT
    ext = ".twbx" if filename.lower().endswith(".twbx") else ".twb"
    store_dir = Path(os.getenv("ASSUREBI_SOURCE_STORE") or str(BACKEND_ROOT / "source_store"))
    p = store_dir / tenant_id / application_id / f"{snapshot_id}{ext}"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(file_bytes)
    return p


def tableau_data_warnings(file_bytes: bytes, filename: str) -> list[str]:
    """Say at upload time whether the row data of a workbook can be read later (Stage 4 builds the model from it)."""
    import io
    import zipfile
    low = filename.lower()
    if low.endswith(".twb"):
        return ["This is a .twb workbook: it has no embedded data. Upload the .twbx, or put each table as a "
                "CSV/Excel file in the data folder, or the model and the parity checks have no rows to use."]
    out: list[str] = []
    try:
        with zipfile.ZipFile(io.BytesIO(file_bytes)) as z:
            names = [n.lower() for n in z.namelist()]
    except zipfile.BadZipFile:
        return ["The .twbx is not a valid zip package."]
    has_flat = any(n.endswith((".csv", ".txt", ".xlsx", ".xls")) for n in names)
    has_hyper = any(n.endswith(".hyper") for n in names)
    if has_hyper:
        try:
            import tableauhyperapi  # noqa: F401
        except Exception:
            out.append("The workbook contains a Hyper extract. Install the 'tableauhyperapi' package on the server "
                       "so its rows can be read, or provide the tables as CSV/Excel files.")
    if not has_flat and not has_hyper:
        out.append("The .twbx contains no embedded data files (the workbook uses a live connection). Provide the "
                   "tables as CSV/Excel files in the data folder.")
    return out
