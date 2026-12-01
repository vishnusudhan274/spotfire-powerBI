"""Reference values from the business: upload (Excel / CSV / pasted table), column mapping, a matched /
unmatched report, and a downloadable request pack. Pure functions: no DB, no network.

Independence: nothing here ever puts a Spotfire value in front of the person who supplies a reference
value. The request pack lists KPIs and slice NAMES only.
"""
from __future__ import annotations

import difflib
import io
import re
from decimal import Decimal, InvalidOperation
from typing import Any, Optional

import pandas as pd

from app.desktop.run_oracle import TOTAL_LABELS, norm_label

MAX_UPLOAD_ROWS = 20000
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
FIELDS = ("kpi", "slice", "value", "tolerance", "owner", "source")
_HEADER_HINTS = {
    "kpi": ("kpi", "metric", "measure", "calculation", "name", "indicator"),
    "slice": ("slice", "filter", "segment", "dimension", "breakdown", "context", "group"),
    "value": ("value", "expected", "amount", "number", "result", "figure"),
    "tolerance": ("tolerance", "variance", "allowed"),
    "owner": ("owner", "approved", "responsible"),
    "source": ("source", "document", "report", "reference"),
}
_CURRENCY = re.compile(r"(?i)(usd|eur|gbp|inr|rs\.?|us\$|[$€£₹¥])")


# ------------------------------------------------------------------ numbers
def normalise_number(raw: Any) -> tuple[Optional[Decimal], list[str]]:
    """'$1,234.50' / '1.234,50' / '(12)' / '12.5%' / '1,23,456' -> (Decimal, notes). Never guesses units:
    '1.2M' or 'about 5' return (None, ...) so the row is reported instead of silently misread."""
    notes: list[str] = []
    if raw is None or (not isinstance(raw, str) and pd.isna(raw)):
        return None, ["empty"]
    if isinstance(raw, bool):
        return None, ["not a number"]
    if isinstance(raw, (int, float, Decimal)):
        try:
            return Decimal(str(raw)), notes
        except InvalidOperation:
            return None, ["not a number"]
    t = str(raw).strip().replace("\u2212", "-").replace("\u00a0", " ")
    if not t:
        return None, ["empty"]
    if _CURRENCY.search(t):
        t = _CURRENCY.sub("", t)
        notes.append("currency removed")
    t = t.strip()
    neg = False
    if t.startswith("(") and t.endswith(")"):
        neg, t = True, t[1:-1].strip()
        notes.append("brackets read as negative")
    if t.endswith("-") and not t.startswith("-"):
        neg, t = True, t[:-1].strip()
    pct = t.endswith("%")
    if pct:
        t = t[:-1].strip()
        notes.append("percent")
    t = t.replace(" ", "")
    if not re.fullmatch(r"[+-]?[0-9][0-9.,]*|[+-]?[.,][0-9]+", t):
        return None, ["not a plain number"]
    if "," in t and "." in t:
        if t.rfind(",") > t.rfind("."):            # 1.234,56 (European)
            t = t.replace(".", "").replace(",", ".")
        else:                                      # 1,234.56
            t = t.replace(",", "")
        notes.append("thousands separators removed")
    elif "," in t:
        head, _, tail = t.rpartition(",")
        if re.fullmatch(r"\d{1,3}(,\d{2,3})+", t):  # 1,234 or 1,23,456 (Indian grouping)
            t = t.replace(",", "")
            notes.append("thousands separators removed")
        elif tail.isdigit() and len(tail) != 3 and head.count(",") == 0:
            t = head + "." + tail                  # 12,5 -> 12.5
            notes.append("decimal comma read as a point")
        else:
            return None, ["ambiguous separators"]
    elif t.count(".") > 1:
        if re.fullmatch(r"\d{1,3}(\.\d{3})+", t):
            t = t.replace(".", "")
            notes.append("thousands separators removed")
        else:
            return None, ["ambiguous separators"]
    try:
        d = Decimal(t)
    except InvalidOperation:
        return None, ["not a plain number"]
    if neg:
        d = -d
    if pct:
        d = d  # kept as the percent number; the caller decides ratio vs percent (see analyze)
    return d, (notes + ["%"] if pct else notes)


# ------------------------------------------------------------------ reading a table
def read_table(data: Optional[bytes], filename: str = "", pasted: Optional[str] = None,
               sheet: Optional[str] = None) -> dict:
    """-> {columns, rows (list of dict of str), sheets, sheet, truncated}. Raises ValueError with a plain message."""
    if pasted is not None and str(pasted).strip():
        text = str(pasted)
        sep = "\t" if "\t" in text.splitlines()[0] else (";" if text.splitlines()[0].count(";") > text.splitlines()[0].count(",") else ",")
        df = pd.read_csv(io.StringIO(text), sep=sep, dtype=str, keep_default_na=False)
        return _frame(df, [], "pasted")
    if not data:
        raise ValueError("Upload a file or paste a table.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValueError("The file is larger than 10 MB.")
    name = (filename or "").lower()
    try:
        if name.endswith((".xlsx", ".xlsm")):
            xl = pd.ExcelFile(io.BytesIO(data), engine="openpyxl")
            chosen = sheet if sheet in xl.sheet_names else xl.sheet_names[0]
            return _frame(xl.parse(chosen, dtype=str, keep_default_na=False), xl.sheet_names, chosen)
        if name.endswith(".xls"):
            raise ValueError("Old .xls files are not supported. Save the file as .xlsx or .csv.")
        text = data.decode("utf-8-sig", errors="replace")
        first = text.splitlines()[0] if text.strip() else ""
        sep = "\t" if "\t" in first else (";" if first.count(";") > first.count(",") else ",")
        return _frame(pd.read_csv(io.StringIO(text), sep=sep, dtype=str, keep_default_na=False), [], "csv")
    except ValueError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"The file could not be read as a table: {exc}") from exc


def _frame(df: pd.DataFrame, sheets: list[str], sheet: str) -> dict:
    df = df.loc[:, [c for c in df.columns if str(c).strip() and not str(c).startswith("Unnamed")]]
    truncated = len(df) > MAX_UPLOAD_ROWS
    df = df.head(MAX_UPLOAD_ROWS)
    df.columns = [str(c).strip() for c in df.columns]
    rows = [{c: str(v).strip() for c, v in r.items()} for r in df.to_dict("records")]
    rows = [r for r in rows if any(r.values())]
    if not rows:
        raise ValueError("The table has no rows.")
    return {"columns": list(df.columns), "rows": rows, "sheets": sheets, "sheet": sheet, "truncated": truncated}


def suggest_mapping(columns: list[str]) -> dict[str, Optional[str]]:
    out: dict[str, Optional[str]] = {}
    used: set[str] = set()
    for fld in FIELDS:
        pick = None
        for c in columns:
            if c not in used and any(h in c.lower() for h in _HEADER_HINTS[fld]):
                pick = c
                break
        if pick:
            used.add(pick)
        out[fld] = pick
    return out


# ------------------------------------------------------------------ targets (names only, never values)
def plan_targets(plan: dict, tables: dict[str, pd.DataFrame], max_slices: int = 8, settings=None) -> list[dict]:
    """Per KPI: its Total and the slices a reference value can be given for. Names only, never values.

    Slices come from (1) the filters the journeys apply (the states a business user actually looks at) and
    (2) the most frequent values of the slice columns. This does not depend on ASSUREBI_PARITY_SLICES."""
    from app.powerbi.queries import slice_columns

    by_item = {m["itemId"]: m for m in plan.get("measures", [])}
    out: dict[str, dict] = {}
    for iid, m in by_item.items():
        out[iid] = {"itemId": iid, "itemName": m["itemName"], "table": m["table"],
                    "expression": m.get("expression"), "slices": ["Total"]}
    for t in out.values():
        labels: list[str] = []
        for j in plan.get("journeys", []):
            if j.get("table") != t["table"]:
                continue
            for st in j["steps"]:
                f = st.get("filters") or []
                if len(f) == 1 and (f[0].get("op") or "eq") == "eq":
                    labels.append(f"{f[0]['col']}={f[0]['value']}")
        df = tables.get(t["table"])
        if df is not None and settings is not None:
            for col in slice_columns(settings, df):
                vc = df[col].astype(str).value_counts().head(max_slices)
                labels += [f"{col}={v}" for v in vc.index]
        for q in plan.get("queries", []):
            if q["kind"] == "measure_slice" and q["item_id"] == t["itemId"] and df is not None \
                    and q.get("slice_col") in df.columns:
                vc = df[q["slice_col"]].astype(str).value_counts().head(max_slices)
                labels += [f"{q['slice_col']}={v}" for v in vc.index]
        for lab in labels:
            if lab not in t["slices"]:
                t["slices"].append(lab)
    return list(out.values())


# ------------------------------------------------------------------ matching
def _name_key(x: Any) -> str:
    return re.sub(r"\s+", " ", re.sub(r"\s+parity$", "", str(x or "").strip().lower()))


def analyze(rows: list[dict], mapping: dict, targets: list[dict], aliases: Optional[dict] = None,
            ratio_hint: Optional[dict] = None) -> dict:
    """Match uploaded rows to KPIs and slices.

    aliases     {raw KPI text: itemId} chosen by the person for rows that did not match.
    ratio_hint  {itemId: True} when the KPI's total is a ratio (|value| <= 1.5): a '%' cell is then divided by 100.
    -> {matched, unmatched, summary}; matched rows carry normalised value + notes; unmatched carry a reason
       and close suggestions so the person can map them.
    """
    for need in ("kpi", "value"):
        if not mapping.get(need):
            raise ValueError(f"Choose the column that holds the {'KPI name' if need == 'kpi' else 'value'}.")
    aliases = {str(k).strip().lower(): v for k, v in (aliases or {}).items()}
    by_id = {t["itemId"]: t for t in targets}
    by_name: dict[str, list[str]] = {}
    for t in targets:
        by_name.setdefault(_name_key(t["itemName"]), []).append(t["itemId"])
    matched, unmatched = [], []
    seen: dict[tuple, int] = {}

    def miss(i, row, reason, sugg=None):
        unmatched.append({"row": i, "kpi": row.get(mapping["kpi"], ""), "slice": row.get(mapping.get("slice") or "", ""),
                          "value": row.get(mapping["value"], ""), "reason": reason, "suggestions": sugg or []})

    for i, row in enumerate(rows, start=2):                       # row 1 is the header
        raw_kpi = row.get(mapping["kpi"], "").strip()
        raw_val = row.get(mapping["value"], "")
        if not raw_kpi and not raw_val.strip():
            continue
        value, notes = normalise_number(raw_val)
        if value is None:
            miss(i, row, f"The value '{raw_val}' is {notes[0]}.")
            continue
        iid = aliases.get(raw_kpi.lower())
        if iid is None:
            hits = by_name.get(_name_key(raw_kpi), [])
            if len(hits) == 1:
                iid = hits[0]
            elif len(hits) > 1:
                miss(i, row, "Several KPIs have this name.", hits)
                continue
        if iid is None or iid not in by_id:
            close = difflib.get_close_matches(_name_key(raw_kpi), list(by_name), n=3, cutoff=0.5)
            miss(i, row, "No KPI with this name.", [by_name[c][0] for c in close])
            continue
        t = by_id[iid]
        raw_slice = row.get(mapping.get("slice") or "", "").strip()
        label = _resolve_slice(raw_slice, t["slices"])
        if label is None:
            miss(i, row, f"The slice '{raw_slice}' is not a slice of {t['itemName']}.", [iid])
            continue
        if "%" in notes:
            notes = [n for n in notes if n != "%"]
            if (ratio_hint or {}).get(iid):
                value, notes = value / Decimal(100), notes + ["percent converted to a ratio"]
            else:
                notes.append("percent kept as a number")
        key = (iid, norm_label(label))
        if key in seen:
            miss(i, row, f"Duplicate of row {seen[key]} (same KPI and slice).")
            continue
        seen[key] = i
        tol, _tn = normalise_number(row.get(mapping.get("tolerance") or "", "")) if mapping.get("tolerance") else (None, [])
        matched.append({"row": i, "itemId": iid, "kpi": t["itemName"], "slice": label, "value": str(value),
                        "tolerance_pct": None if tol is None else str(tol), "notes": notes,
                        "owner": row.get(mapping.get("owner") or "", ""), "source": row.get(mapping.get("source") or "", "")})
    return {"matched": matched, "unmatched": unmatched,
            "summary": {"rows": len(rows), "matched": len(matched), "unmatched": len(unmatched),
                        "kpis": len({m["itemId"] for m in matched})}}


def _resolve_slice(raw: str, slices: list[str]) -> Optional[str]:
    if raw.strip().lower() in TOTAL_LABELS:
        return "Total"
    want = norm_label(raw)
    for s in slices:
        if norm_label(s) == want:
            return s
    if "=" not in raw:                                          # bare value: unique among this KPI's slices
        hits = [s for s in slices if "=" in s and s.partition("=")[2].strip().lower() == raw.strip().lower()]
        if len(hits) == 1:
            return hits[0]
    return None


# ------------------------------------------------------------------ export safety + request pack
def safe_cell(value: Any) -> Any:
    """Neutralise spreadsheet formula injection: text starting with = + - @ tab or CR is stored as text."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def request_pack_xlsx(targets: list[dict], app_name: str = "") -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation  # noqa: F401  (kept simple: no validation)

    wb = Workbook()
    ws = wb.active
    ws.title = "Request"
    head = ["KPI", "Slice", "How Spotfire defines it", "Value", "Source (report / document)", "Owner"]
    ws.append(head)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1F3A5F")
    for t in targets:
        for s in t["slices"]:
            ws.append([safe_cell(t["itemName"]), safe_cell(s), safe_cell(t.get("expression") or ""), None, None, None])
    for col, w in zip("ABCDEF", (34, 28, 48, 16, 34, 22)):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "A2"
    info = wb.create_sheet("Instructions")
    for line in (
        f"AssureBI reference value request{(' - ' + app_name) if app_name else ''}",
        "Fill the Value column from your own report, Excel pack or calculation. Leave a row blank if you do not hold a value.",
        "Do not copy values out of Spotfire: the point is an independent check.",
        "Write numbers as plain numbers. Thousands separators, currency symbols and % are understood on upload.",
        "Put where the figure came from in 'Source' and who is responsible in 'Owner'.",
        "Only Total and the largest slices are listed. You can add rows for other slices as 'Column=Value'.",
    ):
        info.append([safe_cell(line)])
    info.column_dimensions["A"].width = 110
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
