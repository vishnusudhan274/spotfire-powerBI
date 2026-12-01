"""Spotfire expression -> DAX measure, and the same expression evaluated on the
source rows (the Spotfire side of the comparison).

Supported: Sum/Count/DistinctCount/Avg/Average/Min/Max over ONE table's columns,
combined with + - * / ( ) and numeric literals. Anything else raises Unsupported
and the metric is reported BLOCKED (never a guessed PASS).
"""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

import pandas as pd


class Unsupported(Exception):
    pass


_AGG_RE = re.compile(
    r"\b(Sum|Count|DistinctCount|CountD|Avg|Average|Min|Max)\s*\(\s*\[([^\]]+)\]\s*\)", re.I)
_RESIDUE_OK = re.compile(r"^[\s0-9.+\-*/()]*$")


def dax_table(name: str) -> str:
    return "'" + name.replace("'", "''") + "'"


def dax_col(table: str, col: str) -> str:
    return f"{dax_table(table)}[{col.replace(']', ']]')}]"


def dax_measure_ref(name: str) -> str:
    return f"[{name.replace(']', ']]')}]"


class ColumnIndex(dict):
    """column name (lower case) -> [(table, column)]; also keeps the tables (the Tableau engine needs the full
    table to evaluate FIXED level-of-detail expressions). Behaves exactly like the plain dict it replaces."""
    tables: dict = {}
    platform = None        # "tableau" when the tables come from a Tableau workbook


def build_column_index(tables: dict[str, pd.DataFrame]) -> dict[str, list[tuple[str, str]]]:
    idx: dict[str, list[tuple[str, str]]] = ColumnIndex()
    idx.tables = tables
    idx.platform = getattr(tables, "platform", None)
    for t, df in tables.items():
        for c in df.columns:
            idx.setdefault(str(c).lower(), []).append((t, str(c)))
    return idx


def _parse(expression: str):
    aggs: list[tuple[str, str]] = []

    def sub(m: re.Match) -> str:
        fn = m.group(1).upper()
        fn = "DISTINCTCOUNT" if fn == "COUNTD" else fn   # Tableau COUNTD
        aggs.append((fn, m.group(2).strip()))
        return f" @{len(aggs) - 1} "

    skeleton = _AGG_RE.sub(sub, (expression or "").strip())
    if not aggs:
        raise Unsupported("No supported aggregation (Sum/Count/DistinctCount/Avg/Min/Max) found.")
    probe = re.sub(r"@\d+", "0", skeleton)
    if not _RESIDUE_OK.match(probe):
        raise Unsupported(f"Unsupported Spotfire syntax: '{probe.strip()[:80]}'")
    return aggs, skeleton


def _resolve(col: str, index) -> tuple[str, str]:
    hits = index.get(col.lower(), [])
    if not hits:
        raise Unsupported(f"Column [{col}] was not found in the extracted source tables.")
    if len(hits) > 1:
        raise Unsupported(f"Column [{col}] exists in several tables; table cannot be resolved.")
    return hits[0]


@dataclass
class Translation:
    dax: str
    table: str
    tier: str = "direct"          # stages read these two; they were missing from the dataclass
    notes: tuple = ()


def _is_num(df: pd.DataFrame, col: str) -> bool:
    return pd.api.types.is_numeric_dtype(df[col]) and not pd.api.types.is_bool_dtype(df[col])


def translate(expression: str, tables: dict[str, pd.DataFrame], index) -> Translation:
    """Simple aggregates first (unchanged); Tableau formulas (IF/CASE/ZN/FIXED LOD/...) go to the Tableau engine."""
    try:
        return _translate_simple(expression, tables, index)
    except Unsupported:
        from app.powerbi.tableau_expr import translate_expr
        if getattr(index, "platform", None) != "tableau":      # Spotfire behaviour is unchanged
            raise
        dax, table, tier, notes = translate_expr(expression, tables, index)
        return Translation(dax, table, tier, notes)


def _translate_simple(expression: str, tables: dict[str, pd.DataFrame], index) -> Translation:
    aggs, skeleton = _parse(expression)
    used = [_resolve(c, index) for _, c in aggs]
    if len({t for t, _ in used}) != 1:
        raise Unsupported("Expression spans several tables (cross-table measures not supported).")
    table = used[0][0]
    out = skeleton
    for i, ((fn, _), (t, c)) in enumerate(zip(aggs, used)):
        numeric = _is_num(tables[t], c)
        if fn in ("SUM", "AVG", "AVERAGE", "MIN", "MAX") and not numeric:
            raise Unsupported(f"{fn} on non-numeric column [{c}] is not supported.")
        dax_fn = {"SUM": "SUM", "AVG": "AVERAGE", "AVERAGE": "AVERAGE", "MIN": "MIN",
                  "MAX": "MAX", "DISTINCTCOUNT": "DISTINCTCOUNTNOBLANK",
                  "COUNT": "COUNT" if numeric else "COUNTA"}[fn]
        out = out.replace(f"@{i}", f"{dax_fn}({dax_col(t, c)})", 1)
    return Translation(" ".join(out.split()), table)


# --------------------------------------------------------------- source side
def _agg(fn: str, s: pd.Series) -> Optional[Decimal]:
    if fn == "COUNT":
        return Decimal(int(s.count()))
    if fn == "DISTINCTCOUNT":
        return Decimal(int(s.nunique(dropna=True)))
    if s.count() == 0:
        return None
    v = {"SUM": s.sum, "AVG": s.mean, "AVERAGE": s.mean, "MIN": s.min, "MAX": s.max}[fn]()
    return Decimal(str(v))


def _safe_eval(expr: str) -> Decimal:
    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return Decimal(str(n.value))
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.USub, ast.UAdd)):
            v = ev(n.operand)
            return -v if isinstance(n.op, ast.USub) else v
        if isinstance(n, ast.BinOp):
            a, b = ev(n.left), ev(n.right)
            if isinstance(n.op, ast.Add):
                return a + b
            if isinstance(n.op, ast.Sub):
                return a - b
            if isinstance(n.op, ast.Mult):
                return a * b
            if isinstance(n.op, ast.Div):
                return a / b
        raise Unsupported("Unsupported arithmetic.")
    return ev(ast.parse(expr, mode="eval"))


def evaluate_source(expression: str, df: pd.DataFrame, table: str, index) -> Optional[Decimal]:
    try:
        return _evaluate_simple(expression, df, table, index)
    except Unsupported:
        from app.powerbi.tableau_expr import evaluate_expr
        if getattr(index, "platform", None) != "tableau":
            raise
        return evaluate_expr(expression, df, table, index)


def _evaluate_simple(expression: str, df: pd.DataFrame, table: str, index) -> Optional[Decimal]:
    aggs, skeleton = _parse(expression)
    out = skeleton
    for i, (fn, col) in enumerate(aggs):
        t, c = _resolve(col, index)
        if t != table:
            raise Unsupported("Expression spans several tables.")
        v = _agg(fn, df[c])
        if v is None:
            return None
        out = out.replace(f"@{i}", f"({v})", 1)
    try:
        return _safe_eval(out.strip())
    except ZeroDivisionError:
        return None
