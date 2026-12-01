"""Journey filters: one value (eq), several values (in) or a numeric range (between).

A plan filter is a dict:
    {"table", "col", "op": "eq" | "in" | "between", "numeric": bool,
     "value": display text,                 # always present; the single value for eq
     "values": [text, ...],                 # in
     "min": "10", "max": "50"}              # between (both ends included)

Every place that applies a filter (the DAX query, the source-side calculation, the Spotfire worksheet text,
the screen) goes through the helpers below, so Power BI and the source always apply the SAME filter.
Pure functions: no database, no network.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any

import pandas as pd

from app.comparator import to_decimal
from app.powerbi.translator import dax_col

EQ, IN, BETWEEN = "eq", "in", "between"
OPS = (EQ, IN, BETWEEN)


def is_numeric(s: pd.Series) -> bool:
    return pd.api.types.is_numeric_dtype(s) and not pd.api.types.is_bool_dtype(s)


def op_of(f: dict) -> str:
    return f.get("op") or EQ


def _num_text(v: Any) -> str:
    d = to_decimal(v)
    if d is None:
        raise ValueError(f"'{v}' is not a plain number.")
    return format(d.normalize(), "f") if d != 0 else "0"


def _dax_text(value: str) -> str:
    return '"' + str(value).replace('"', '""') + '"'


def make(table: str, col: str, op: str, *, numeric: bool = False, value: Any = None,
         values: Any = None, lo: Any = None, hi: Any = None) -> dict:
    if op == BETWEEN:
        a, b = to_decimal(lo), to_decimal(hi)
        if a is None or b is None:
            raise ValueError(f"The range for {col} needs two plain numbers.")
        if a > b:
            raise ValueError(f"The range for {col} starts above where it ends ({lo} > {hi}).")
        return {"table": table, "col": col, "op": BETWEEN, "numeric": True,
                "min": _num_text(lo), "max": _num_text(hi),
                "value": f"{_num_text(lo)} to {_num_text(hi)}"}
    if op == IN:
        vs = [str(v) for v in (values or [])]
        if not vs:
            raise ValueError(f"The list of values for {col} is empty.")
        return {"table": table, "col": col, "op": IN, "numeric": numeric, "values": vs, "value": ", ".join(vs)}
    return {"table": table, "col": col, "op": EQ, "numeric": numeric, "value": str(value)}


# ------------------------------------------------------------------ source side
def mask(df: pd.DataFrame, f: dict) -> pd.Series:
    s = df[f["col"]]
    op = op_of(f)
    if op == BETWEEN:
        n = pd.to_numeric(s, errors="coerce")
        return (n >= float(f["min"])) & (n <= float(f["max"]))
    if op == IN:
        if f.get("numeric"):
            return pd.to_numeric(s, errors="coerce").isin([float(v) for v in f["values"]])
        return s.astype(str).isin([str(v) for v in f["values"]])
    if f.get("numeric"):
        return pd.to_numeric(s, errors="coerce") == float(f["value"])
    return s.astype(str) == str(f["value"])


def apply(df: pd.DataFrame, filters: list[dict]) -> pd.DataFrame:
    for f in filters:
        df = df[mask(df, f)]
    return df


# ------------------------------------------------------------------ Power BI side
def dax_arg(f: dict) -> str:
    """One boolean filter argument for CALCULATE."""
    col = dax_col(f["table"], f["col"])
    op = op_of(f)
    if op == BETWEEN:
        return f"{col} >= {_num_text(f['min'])} && {col} <= {_num_text(f['max'])}"
    lit = (lambda v: _num_text(v)) if f.get("numeric") else _dax_text
    if op == IN:
        return f"{col} IN {{{', '.join(lit(v) for v in f['values'])}}}"
    return f"{col} = {lit(f['value'])}"


# ------------------------------------------------------------------ text for people
def describe(f: dict) -> str:
    op = op_of(f)
    if op == BETWEEN:
        return f"{f['col']} between {f['min']} and {f['max']} (both included)"
    if op == IN:
        return f"{f['col']} in ({', '.join(f['values'])})"
    return f"{f['col']} = {f['value']}"


def value_text(f: dict) -> str:
    return str(f.get("value", ""))


def describe_all(filters: list[dict]) -> str:
    return " AND ".join(describe(f) for f in filters) if filters else "None (no filters)"


def to_definition(f: dict) -> dict:
    """Plan filter -> the form/JSON definition filter."""
    op = op_of(f)
    if op == BETWEEN:
        return {"field": f["col"], "op": BETWEEN, "min": f["min"], "max": f["max"]}
    if op == IN:
        return {"field": f["col"], "op": IN, "values": list(f["values"])}
    return {"field": f["col"], "op": EQ, "value": f["value"]}
