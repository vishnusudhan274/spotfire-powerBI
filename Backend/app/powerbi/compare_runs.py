"""
Compare two runs of the same DAX queries using app.comparator.

    source = our run (the reference)
    target = Vishnu's run (the one just collected)
    oracle = optional approved values; with it the comparison is three-way and
             can PASS, without it the comparator is parity-only and never PASSes.

Row matching: columns like Sales[Product] are keys; columns like [Revenue]
(measures) are values. A query with no key columns (e.g. totals) is a single
row with an empty key.
"""
from __future__ import annotations

from collections import Counter
from typing import Any, Optional

from app.comparator import (
    BLOCKED, FAIL, INCONCLUSIVE, PASS, SKIPPED, compare_datasets,
)


def split_columns(*row_sets: list[dict]) -> tuple[list[str], list[str]]:
    cols: list[str] = []
    for rows in row_sets:
        for row in rows:
            for c in row:
                if c not in cols:
                    cols.append(c)
    keys = [c for c in cols if not c.startswith("[")]
    values = [c for c in cols if c.startswith("[")]
    return keys, values


def _tolerance(query: dict) -> tuple[Any, Any]:
    tol = query.get("tolerance") or {}
    return tol.get("abs"), tol.get("rel_pct")


def compare_query(
    query: dict,
    source_rows: list[dict],
    target_rows: list[dict],
    oracle_rows: Optional[list[dict]] = None,
) -> list[dict]:
    name = query["name"]
    abs_tol, rel_tol = _tolerance(query)
    key_fields, value_fields = split_columns(source_rows, target_rows)
    out: list[dict] = []

    # Different column sets on the two sides is a schema failure.
    src_cols = {c for r in source_rows for c in r}
    tgt_cols = {c for r in target_rows for c in r}
    if source_rows and target_rows and src_cols != tgt_cols:
        diff = sorted(src_cols ^ tgt_cols)
        out.append({
            "query": name, "value_field": None, "key": {},
            "source_value": None, "target_value": None, "oracle_value": None,
            "verdict": FAIL, "classification": "COLUMN_MISMATCH",
            "reason": f"Columns differ between the two runs: {', '.join(diff)}",
            "tolerance_source": None, "mode": None,
        })

    if not value_fields:
        # Nothing numeric to compare (e.g. both sides returned zero rows).
        if not source_rows and not target_rows:
            out.append({
                "query": name, "value_field": None, "key": {},
                "source_value": None, "target_value": None, "oracle_value": None,
                "verdict": INCONCLUSIVE, "classification": "NO_ROWS",
                "reason": "Both runs returned no rows.",
                "tolerance_source": None, "mode": None,
            })
        return out

    for field in value_fields:
        results = compare_datasets(
            source_rows, target_rows, key_fields, field,
            oracle_rows=oracle_rows, abs_tol=abs_tol, rel_tol_pct=rel_tol,
        )
        for r in results:
            out.append({"query": name, "value_field": field, **r})
    return out


def compare_runs(
    queries: list[dict],
    source_results: dict[str, list],
    target_results: dict[str, list],
    oracle_results: Optional[dict[str, list]] = None,
) -> list[dict]:
    rows: list[dict] = []
    for q in queries:
        name = q["name"]
        oracle = None
        if oracle_results is not None:
            oracle = oracle_results.get(name)
        rows.extend(compare_query(
            q, source_results.get(name, []), target_results.get(name, []), oracle
        ))
    return rows


def summarize(rows: list[dict], strict: bool = False) -> dict[str, Any]:
    counts = Counter(r["verdict"] for r in rows)
    bad = counts[FAIL] + counts[BLOCKED]
    if bad:
        overall = "MISMATCH"
    elif counts[INCONCLUSIVE] or counts[SKIPPED]:
        overall = "PARITY_OK_UNVERIFIED"
    else:
        overall = "PASS"
    if strict and overall != "PASS":
        exit_code = 1
    else:
        exit_code = 1 if overall == "MISMATCH" else 0
    return {
        "overall": overall,
        "exit_code": exit_code,
        "strict": strict,
        "counts": {k: counts.get(k, 0) for k in (PASS, FAIL, BLOCKED, INCONCLUSIVE, SKIPPED)},
        "total": len(rows),
    }
