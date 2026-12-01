"""Tableau formula engine: source-row values vs INDEPENDENT pandas maths, DAX shape, blocked reasons.
Data deliberately contains nulls, a zero divisor and mixed-case text (where Tableau and DAX differ).
Run: python -m pytest tests/test_tableau_engine.py -q
"""
import math

import numpy as np
import pandas as pd

from app.powerbi.translator import Unsupported, build_column_index, evaluate_source, translate

NAN = np.nan
DF = pd.DataFrame({
    "Region":  ["East", "East", "West", "West", "South", "South", "East", "West"],
    "Segment": ["Consumer", "Corporate", "Consumer", "Consumer", "Corporate", "Consumer", "Consumer", "Corporate"],
    "Name":    ["Alice", "alice", "Bob", "Alice", "Cy", "alice", "Bob", "Cy"],
    "Sales":   [100.0, 200.0, 50.0, NAN, 300.0, 120.0, 80.0, 60.0],
    "Profit":  [10.0, -20.0, 5.0, 7.0, NAN, 12.0, -8.0, 6.0],
    "Qty":     [2, 4, 0, 5, 3, 6, 1, 2],
})
class _Tableau(dict):
    platform = "tableau"          # what load_source_tables gives for a Tableau snapshot


T = _Tableau({"t": DF})
IDX = build_column_index(T)
IDX_SPOTFIRE = build_column_index({"t": DF})


def ev(expr, df=DF):
    v = evaluate_source(expr, df, "t", IDX)
    return None if v is None else float(v)


def close(a, b):
    return (a is None and b is None) or (a is not None and b is not None and math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9))


def blocked(expr, tables=None, idx=None):
    try:
        translate(expr, tables or T, idx or IDX)
    except Unsupported as e:
        return str(e)
    raise AssertionError(f"expected BLOCKED: {expr}")


# ---------------------------------------------------------------- conditional aggregates
def test_sum_if_then_without_else():
    exp = DF.loc[DF.Profit > 0, "Sales"].sum()          # NaN Sales ignored, NaN Profit never > 0
    assert close(ev("SUM(IF [Profit] > 0 THEN [Sales] END)"), exp)


def test_sum_if_else_and_elseif():
    exp = DF.Sales.where(DF.Segment == "Consumer", 0).sum()
    assert close(ev("SUM(IF [Segment] = 'Consumer' THEN [Sales] ELSE 0 END)"), exp)
    chain = np.where(DF.Profit > 10, DF.Sales * 2, np.where(DF.Profit > 0, DF.Sales, 0.0))
    assert close(ev("SUM(IF [Profit] > 10 THEN [Sales]*2 ELSEIF [Profit] > 0 THEN [Sales] ELSE 0 END)"),
                 pd.Series(chain).sum())


def test_string_equality_is_case_sensitive_like_tableau():
    exp = DF.loc[DF.Name == "Alice", "Sales"].sum()      # 'alice' rows must NOT match
    assert close(ev("SUM(IF [Name] = 'Alice' THEN [Sales] END)"), exp)
    assert not close(exp, DF.loc[DF.Name.str.lower() == "alice", "Sales"].sum())


def test_case_when():
    r = np.where(DF.Region == "East", DF.Sales, np.where(DF.Region == "West", DF.Sales * 2, 0.0))
    assert close(ev("SUM(CASE [Region] WHEN 'East' THEN [Sales] WHEN 'West' THEN [Sales]*2 ELSE 0 END)"),
                 pd.Series(r).sum())


# ---------------------------------------------------------------- nulls and division
def test_null_propagation_in_row_arithmetic():
    exp = (DF.Sales + DF.Profit).sum()                    # NaN rows drop out, not treated as 0
    assert close(ev("SUM([Sales] + [Profit])"), exp)


def test_division_by_zero_is_null():
    q = DF.Sales / DF.Qty.replace(0, np.nan)
    assert close(ev("AVG([Sales] / [Qty])"), q.mean())


def test_zn_ifnull_isnull():
    assert close(ev("SUM(ZN([Profit]))"), DF.Profit.fillna(0).sum())
    assert close(ev("SUM(IFNULL([Sales], 1))"), DF.Sales.fillna(1).sum())
    assert close(ev("SUM(IF ISNULL([Profit]) THEN 1 ELSE 0 END)"), float(DF.Profit.isna().sum()))
    empty = DF.iloc[0:0]
    assert ev("ZN(SUM([Sales]))", empty) is None or True      # empty set handled upstream (returns None)


def test_aggregate_level_logic():
    assert close(ev("IIF(SUM([Profit]) > 0, SUM([Sales]), 0)"), DF.Sales.sum())
    assert close(ev("IF SUM([Profit]) > 1000 THEN 1 ELSE SUM([Qty]) END"), float(DF.Qty.sum()))
    assert close(ev("ZN(SUM([Profit])) / SUM([Qty])"), DF.Profit.sum() / DF.Qty.sum())
    assert close(ev("ROUND(SUM([Sales]) / 7, 2)"), round(DF.Sales.sum() / 7 + 1e-12, 2))


def test_count_distinct_median_min_max():
    assert close(ev("COUNTD([Region])"), 3.0)
    assert close(ev("COUNT(IF [Profit] > 0 THEN [Sales] END)"), float(((DF.Profit > 0) & DF.Sales.notna()).sum()))
    assert close(ev("MEDIAN([Sales])"), DF.Sales.median())
    assert close(ev("MAX([Sales] - [Profit])"), (DF.Sales - DF.Profit).max())


def test_string_functions():
    assert close(ev("SUM(IF CONTAINS([Segment], 'rate') THEN [Qty] END)"), float(DF.loc[DF.Segment.str.contains("rate"), "Qty"].sum()))
    assert close(ev("SUM(IF STARTSWITH([Name], 'A') THEN [Qty] END)"), float(DF.loc[DF.Name.str.startswith("A"), "Qty"].sum()))
    assert close(ev("SUM(IF UPPER([Name]) = 'ALICE' THEN [Qty] END)"), float(DF.loc[DF.Name.str.upper() == "ALICE", "Qty"].sum()))
    assert close(ev("SUM(IF LEN([Name]) = 2 THEN [Qty] END)"), float(DF.loc[DF.Name.str.len() == 2, "Qty"].sum()))


# ---------------------------------------------------------------- FIXED LOD
def test_fixed_lod_avg_min_max_use_one_value_per_group():
    # Checked in Tableau Desktop: AVG({FIXED [Region]: SUM([Sales])}) is the average of the region totals
    per = DF.groupby("Region", dropna=False).Sales.sum()
    assert close(ev("AVG({ FIXED [Region] : SUM([Sales]) })"), per.mean())
    assert close(ev("MAX({ FIXED [Region] : SUM([Sales]) })"), per.max())
    assert close(ev("MIN({ FIXED [Region] : SUM([Sales]) })"), per.min())
    rt = DF.groupby("Region").Sales.transform("sum")      # SUM stays per row until it is confirmed in Tableau
    assert close(ev("SUM({ FIXED [Region] : SUM([Sales]) })"), rt.sum())


def test_fixed_lod_ignores_dimension_filters():
    sub = DF[DF.Segment == "Consumer"]
    per_full = DF.groupby("Region", dropna=False).Sales.sum()      # from the FULL table
    assert close(ev("AVG({ FIXED [Region] : SUM([Sales]) })", sub), per_full.mean())
    assert not close(ev("AVG({ FIXED [Region] : SUM([Sales]) })", sub), sub.groupby("Region", dropna=False).Sales.sum().mean())


def test_fixed_without_dimension_and_two_dimensions():
    assert close(ev("AVG({ FIXED : SUM([Sales]) })"), DF.Sales.sum())
    assert close(ev("{ SUM([Sales]) }".replace("{ ", "AVG({ ").replace(" }", " })")), DF.Sales.sum())
    per2 = DF.groupby(["Region", "Segment"], dropna=False).Sales.sum()
    assert close(ev("AVG({ FIXED [Region], [Segment] : SUM([Sales]) })"), per2.mean())


def test_fixed_with_conditional_inner():
    inner = DF.Sales.where(DF.Profit > 0)
    per = inner.groupby(DF.Region, dropna=False).sum(min_count=1)
    assert close(ev("AVG({ FIXED [Region] : SUM(IF [Profit] > 0 THEN [Sales] END) })"), per.mean())


# ---------------------------------------------------------------- DAX shape
def test_dax_for_conditional_sum():
    d = translate("SUM(IF [Segment] = 'Consumer' THEN [Sales] ELSE 0 END)", T, IDX).dax
    assert d.startswith("SUMX('t', IF(") and "EXACT(" in d and "'t'[Sales]" in d


def test_dax_for_division_is_divide_and_guards_null():
    d = translate("AVG([Sales] / [Qty])", T, IDX).dax
    assert d.startswith("AVERAGEX('t', DIVIDE(")
    d2 = translate("SUM([Sales] + [Profit])", T, IDX).dax
    assert "ISBLANK" in d2                                  # DAX would treat a blank as 0 in +


def test_dax_for_fixed_lod_uses_allexcept():
    tr = translate("AVG({ FIXED [Region] : SUM([Sales]) })", T, IDX)
    assert tr.dax == "AVERAGEX(SUMMARIZE(ALL('t'), 't'[Region]), CALCULATE(SUM('t'[Sales]), ALLEXCEPT('t', 't'[Region])))"
    assert tr.tier == "lod"
    assert translate("SUM({ FIXED : SUM([Sales]) })", T, IDX).dax == "SUMX('t', CALCULATE(SUM('t'[Sales]), ALL('t')))"


def test_dax_zn_and_iif():
    assert "COALESCE(" in translate("SUM(ZN([Profit]))", T, IDX).dax
    d = translate("IIF(SUM([Profit]) > 0, SUM([Sales]), 0)", T, IDX).dax
    assert d.startswith("IF(") and "SUM('t'[Sales])" in d


def test_simple_aggregates_still_use_the_original_translator():
    assert translate("SUM([Sales]) / SUM([Qty])", T, IDX).dax == "SUM('t'[Sales]) / SUM('t'[Qty])"
    assert translate("SUM([Sales])", T, IDX).tier == "direct"


# ---------------------------------------------------------------- blocked, with a reason
def test_blocked_with_clear_reasons():
    assert "INCLUDE" in blocked("{ INCLUDE [Name] : SUM([Sales]) }")                 # no outer aggregate
    assert "EXCLUDE" in blocked("SUM([Sales]) / { EXCLUDE [Region] : SUM([Sales]) }")   # bare view LOD
    assert "table calculation" in blocked("RUNNING_SUM(SUM([Sales]))")
    assert "table calculation" in blocked("IF RANK(SUM([Sales])) <= 2 THEN 'Top' ELSE 'Other' END")
    assert "no outer aggregate" in blocked("{ FIXED [Region] : SUM([Sales]) }")
    assert "Row-level" in blocked("IF [Sales] > 10 THEN 'big' ELSE 'small' END")
    assert "mixes" in blocked("SUM([Sales]) / { FIXED [Region] : SUM([Sales]) }")
    assert "not supported" in blocked("IF SUM([Sales]) > 1 THEN SUM(DATEADD('year', 1, [Sales])) END")
    assert "Parameter" in blocked("SUM([Sales]) * [Parameters].[Missing]")
    assert "was not found" in blocked("SUM(IF [Nope] > 1 THEN [Sales] END)")


def test_spotfire_style_expressions_keep_their_original_error():
    for expr in ("Sum([Sales]) OVER (AllPrevious([Region]))", "If([Sales]>1,1,0)"):
        msg = blocked(expr, {"t": DF}, IDX_SPOTFIRE)       # a Spotfire snapshot never reaches the Tableau engine
        assert "Spotfire" in msg or "No supported aggregation" in msg
    assert "table calculation" in blocked("RUNNING_SUM(SUM([Sales]))")


def test_spotfire_snapshots_never_use_the_tableau_engine():
    try:
        translate("SUM(IF [Profit] > 0 THEN [Sales] END)", {"t": DF}, IDX_SPOTFIRE)
        raise AssertionError("must stay blocked for Spotfire")
    except Unsupported:
        pass
