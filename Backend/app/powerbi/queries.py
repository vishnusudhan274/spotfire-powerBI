"""The DAX query plan. Names are stable so an oracle file can reference them."""
from __future__ import annotations

import os
from dataclasses import asdict, dataclass
from typing import Optional

import pandas as pd

from app.powerbi.config import Settings
from app.powerbi.translator import dax_col, dax_measure_ref, dax_table


@dataclass
class PlannedQuery:
    name: str
    kind: str          # table_rows | measure_total | measure_slice
    item_id: str
    item_name: str
    table: str
    measure: Optional[str]
    slice_col: Optional[str]
    dax: str

    def as_dict(self) -> dict:
        return asdict(self)


def slice_columns(s: Settings, df: pd.DataFrame) -> list[str]:
    cands = []
    for c in df.columns:
        col = df[c]
        if (pd.api.types.is_object_dtype(col) or pd.api.types.is_string_dtype(col)) \
                and col.isna().sum() == 0 and 2 <= col.nunique() <= s.slice_max_card:
            cands.append((col.nunique(), str(c)))
    return [c for _, c in sorted(cands)[: s.slices_per_table]]


def table_query(item_id: str, item_name: str, table: str) -> PlannedQuery:
    return PlannedQuery(f"rows:{item_id}", "table_rows", item_id, item_name, table, None, None,
                        f'EVALUATE ROW("Rows", COUNTROWS({dax_table(table)}))')


def measure_queries(s: Settings, item_id: str, item_name: str, table: str,
                    measure: str, df: pd.DataFrame) -> list[PlannedQuery]:
    ref = dax_measure_ref(measure)
    out = [PlannedQuery(f"total:{item_id}", "measure_total", item_id, item_name, table, measure,
                        None, f'EVALUATE ROW("{measure}", {ref})')]
    # Stage 5 compares totals and row counts only. Filter / slice behaviour is checked by the
    # journey replay (Stage 6). Set ASSUREBI_PARITY_SLICES=1 to bring the per-slice rows back.
    slice_cols = slice_columns(s, df) if os.getenv("ASSUREBI_PARITY_SLICES", "0") == "1" else []
    for col in slice_cols:
        out.append(PlannedQuery(
            f"slice:{item_id}:{col}", "measure_slice", item_id, item_name, table, measure, col,
            f'EVALUATE SUMMARIZECOLUMNS({dax_col(table, col)}, "{measure}", {ref})'))
    return out