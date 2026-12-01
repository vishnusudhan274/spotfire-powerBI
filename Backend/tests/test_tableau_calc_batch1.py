"""Batch 1 of the Tableau calculation engine: INCLUDE / EXCLUDE (KPI level), %, ^, COUNTD of an expression, math and
text functions. Every source-row value is compared with INDEPENDENT pandas/python maths. Data has nulls, a zero
divisor, negatives and a null dimension (the places where Tableau and DAX differ).
Run: python -m pytest tests/test_tableau_calc_batch1.py -q
"""
import math
import re

import numpy as np
import pandas as pd
import pytest

from app.powerbi.translator import Unsupported, build_column_index, evaluate_source, translate

NAN = np.nan
DF = pd.DataFrame({
    "Region":  ["East", "East", "West", "West", "South", "South", "East", "West", None],
    "Segment": ["Consumer", "Corporate", "Consumer", "Consumer", "Corporate", "Consumer", "Consumer", "Corporate", "Consumer"],
    "Name":    [" Alice ", "alice", "Bob", "Alice", "Cy", "alice", "Bob", "Cy", "Dee"],
    "Sales":   [100.0, 200.0, 50.0, NAN, 300.0, 120.0, 80.0, 60.0, 40.0],
    "Profit":  [10.0, -20.0, 5.0, 7.0, NAN, 12.0, -8.0, 6.0, 4.0],
    "Qty":     [2, 4, 0, 5, 3, 6, 1, 2, 7],
})


class _Tableau(dict):
    platform = "tableau"


T = _Tableau({"t": DF})
IDX = build_column_index(T)


def ev(expr, df=DF):
    v = evaluate_source(expr, df, "t", IDX)
    return None if v is None else float(v)


def close(a, b):
    return (a is None and b is None) or (a is not None and b is not None and math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9))


def dax(expr):
    return translate(expr, T, IDX).dax


def blocked(expr):
    with pytest.raises(Unsupported) as e:
        translate(expr, T, IDX)
    return str(e.value)


def balanced(d):
    depth = 0
    for ch in re.sub(r'"[^"]*"', "", d):
        depth += (ch == "(") - (ch == ")")
        assert depth >= 0
    return depth == 0


# ------------------------------------------------------------------ INCLUDE
def test_include_groups_inside_the_filters_and_outer_aggregates_the_groups():
    per = DF.groupby("Region", dropna=False).Sales.sum(min_count=1)        # a null region is a group of its own
    assert close(ev("AVG({ INCLUDE [Region] : SUM([Sales]) })"), per.mean())
    assert close(ev("SUM({ INCLUDE [Region] : SUM([Sales]) })"), per.sum())
    assert close(ev("MAX({ INCLUDE [Region] : SUM([Sales]) })"), per.max())
    assert close(ev("MIN({ INCLUDE [Region] : SUM([Sales]) })"), per.min())
    assert close(ev("MEDIAN({ INCLUDE [Region] : SUM([Sales]) })"), per.median())
    assert close(ev("COUNT({ INCLUDE [Region] : SUM([Sales]) })"), float(per.count()))


def test_include_respects_filters_unlike_fixed():
    d = DF[DF.Segment == "Consumer"]
    assert close(ev("AVG({ INCLUDE [Region] : SUM([Sales]) })", d),
                 d.groupby("Region", dropna=False).Sales.sum(min_count=1).mean())
    fixed_full = DF.groupby("Region", dropna=False).Sales.sum().mean()      # one value per region, whole table
    assert close(ev("AVG({ FIXED [Region] : SUM([Sales]) })", d), fixed_full)


def test_include_with_two_dimensions_and_conditional_inner():
    d = DF.assign(x=DF.Sales.where(DF.Profit > 0))
    exp = d.groupby(["Region", "Segment"], dropna=False).x.sum(min_count=1).mean()
    assert close(ev("AVG({ INCLUDE [Region], [Segment] : SUM(IF [Profit] > 0 THEN [Sales] END) })"), exp)


def test_include_dax_shape():
    d = dax("AVG({ INCLUDE [Region] : SUM([Sales]) })")
    assert d == "AVERAGEX(SUMMARIZE('t', 't'[Region]), CALCULATE(SUM('t'[Sales])))"
    assert not any("FIXED" in n for n in translate("AVG({ INCLUDE [Region] : SUM([Sales]) })", T, IDX).notes)
    assert translate("AVG({ INCLUDE [Region] : SUM([Sales]) })", T, IDX).tier == "lod"


# ------------------------------------------------------------------ EXCLUDE
def test_exclude_at_kpi_level_is_the_filtered_inner_aggregate():
    for fn in ("SUM", "AVG", "MIN", "MAX", "MEDIAN"):
        pyfn = {"SUM": DF.Sales.sum, "AVG": DF.Sales.mean, "MIN": DF.Sales.min, "MAX": DF.Sales.max,
                "MEDIAN": DF.Sales.median}[fn]
        assert close(ev(f"{fn}({{ EXCLUDE [Region] : SUM([Sales]) }})"), DF.Sales.sum()), fn
    assert dax("SUM({ EXCLUDE [Region] : SUM([Sales]) })") == "SUM('t'[Sales])"


def test_view_lod_must_be_the_direct_argument_of_an_aggregate():
    assert "outer aggregate" in blocked("{ INCLUDE [Region] : SUM([Sales]) }")
    assert "outer aggregate" in blocked("SUM([Sales]) / { EXCLUDE [Region] : SUM([Sales]) }")
    assert "COUNTD" in blocked("COUNTD({ INCLUDE [Region] : SUM([Sales]) })")
    assert "aggregate" in blocked("AVG({ INCLUDE [Region] : [Sales] })")


def test_view_lod_dimension_must_exist():
    assert "Region2" in blocked("AVG({ INCLUDE [Region2] : SUM([Sales]) })")


# ------------------------------------------------------------------ % and ^
def test_modulo_keeps_the_sign_of_the_dividend_and_zero_divisor_is_null():
    exp = pd.Series(np.fmod(DF.Profit.to_numpy(), 3.0))
    assert close(ev("SUM([Profit] % 3)"), exp.sum())                      # -20 % 3 = -2 (not 1)
    zero = DF.Qty.replace(0, np.nan)
    assert close(ev("SUM([Sales] % [Qty])"), pd.Series(np.fmod(DF.Sales, zero)).sum())
    assert close(ev("SUM(IF [Profit] % 2 = 0 THEN [Sales] END)"), DF.Sales[np.fmod(DF.Profit, 2) == 0].sum())
    assert close(ev("SUM([Sales]) % 7"), math.fmod(DF.Sales.sum(), 7))


def test_power_and_negative_base_fraction_is_null():
    assert close(ev("SUM([Qty] ^ 2)"), (DF.Qty.astype(float) ** 2).sum())
    assert close(ev("SUM([Qty] ^ 2 + 1)"), ((DF.Qty.astype(float) ** 2) + 1).sum())      # ^ binds before +
    assert close(ev("SUM(2 ^ [Qty])"), (2.0 ** DF.Qty).sum())
    with np.errstate(invalid="ignore"):
        neg = pd.Series(np.power(DF.Profit.to_numpy(), 0.5))                 # nan for negatives and nulls
    assert close(ev("SUM([Profit] ^ 0.5)"), neg.sum())
    assert close(ev("SUM(-[Qty] ^ 2)"), -(DF.Qty.astype(float) ** 2).sum())    # unary minus applies after ^
    assert close(ev("SUM(2 ^ 3 ^ 2)"), 2.0 ** 9 * len(DF))                    # right associative


def test_modulo_and_power_dax_is_guarded_and_balanced():
    m, p = dax("SUM([Profit] % 3)"), dax("SUM([Qty] ^ 2)")
    assert "TRUNC" in m and "= 0" in m and "BLANK()" in m and balanced(m)
    assert "IFERROR(POWER(" in p and balanced(p)


# ------------------------------------------------------------------ COUNTD of an expression
def test_countd_of_an_expression_ignores_nulls():
    exp = DF.Region.str.upper().nunique()
    assert close(ev("COUNTD(UPPER([Region]))"), float(exp))
    assert close(ev("COUNTD(IF [Profit] > 0 THEN [Region] END)"), float(DF.Region[DF.Profit > 0].nunique()))
    d = dax("COUNTD(UPPER([Region]))")
    assert d.startswith("COUNTROWS(FILTER(DISTINCT(SELECTCOLUMNS('t', \"v\", UPPER('t'[Region]))), NOT(ISBLANK([v]))))")
    assert balanced(d)


# ------------------------------------------------------------------ math and text functions
def test_math_functions_with_nulls_and_domain_errors():
    s = DF.Sales
    assert close(ev("SUM(SQRT([Sales]))"), np.sqrt(s).sum())
    assert close(ev("SUM(SQRT([Profit]))"), np.sqrt(DF.Profit.where(DF.Profit >= 0)).sum())      # negative -> null
    assert close(ev("SUM(LN([Sales]))"), np.log(s).sum())
    assert close(ev("SUM(LOG([Sales]))"), np.log10(s).sum())
    assert close(ev("SUM(LOG([Sales], 2))"), np.log2(s).sum())
    assert close(ev("SUM(EXP([Qty] / 10))"), np.exp(DF.Qty / 10).sum())
    assert close(ev("SUM(POWER([Qty], 3))"), (DF.Qty.astype(float) ** 3).sum())
    assert close(ev("SUM(FLOOR([Profit] / 3))"), np.floor(DF.Profit / 3).sum())
    assert close(ev("SUM(CEILING([Profit] / 3))"), np.ceil(DF.Profit / 3).sum())              # negatives round toward +inf
    assert close(ev("SUM(SIGN([Profit]))"), np.sign(DF.Profit).sum())
    assert close(ev("SUM(MAX([Sales], [Profit]))"),
                 pd.Series(np.where(s.isna() | DF.Profit.isna(), np.nan, np.maximum(s, DF.Profit))).sum())
    assert close(ev("SUM(MIN([Sales], 100))"),
                 pd.Series(np.where(s.isna(), np.nan, np.minimum(s, 100))).sum())


def test_text_functions():
    assert close(ev("COUNT(IF LEFT([Name], 1) = 'A' THEN [Name] END)"), float(DF.Name.str[:1].eq("A").sum()))
    assert close(ev("COUNT(IF RIGHT([Name], 2) = 'ce' THEN [Name] END)"), float(DF.Name.str[-2:].eq("ce").sum()))
    assert close(ev("COUNT(IF TRIM([Name]) = 'Alice' THEN [Name] END)"), float(DF.Name.str.strip().eq("Alice").sum()))


def test_aggregate_level_math_and_two_argument_min_max():
    assert close(ev("SQRT(SUM([Sales]))"), math.sqrt(DF.Sales.sum()))
    assert close(ev("MAX(SUM([Sales]), 1000)"), max(DF.Sales.sum(), 1000.0))
    assert close(ev("MIN(SUM([Sales]), SUM([Profit]))"), min(DF.Sales.sum(), DF.Profit.sum()))
    assert close(ev("FLOOR(SUM([Sales]) / 7)"), math.floor(DF.Sales.sum() / 7))
    assert close(ev("SUM([Sales]) ^ 2"), DF.Sales.sum() ** 2)


def test_every_generated_dax_has_balanced_parentheses():
    for e in ("SUM([Qty] ^ 2)", "SUM(SQRT([Sales]))", "SUM(LOG([Sales], 2))", "SUM(MAX([Sales], [Profit]))",
              "AVG({ INCLUDE [Region], [Segment] : SUM([Sales]) })", "SUM(FLOOR([Profit] / 3))",
              "COUNTD(UPPER([Region]))", "SUM([Profit] % 3)"):
        assert balanced(dax(e)), e


def test_table_calcs_and_dates_stay_blocked_with_a_reason():
    assert "table calculation" in blocked("RUNNING_SUM(SUM([Sales]))")
    assert "table calculation" in blocked("SUM([Sales]) / TOTAL(SUM([Sales]))")


def test_spotfire_behaviour_is_untouched():
    class _Sf(dict):
        platform = "spotfire"
    sf = _Sf({"t": DF})
    with pytest.raises(Unsupported):
        translate("AVG({ INCLUDE [Region] : SUM([Sales]) })", sf, build_column_index(sf))


# ------------------------------------------------------------------ date parts (as numbers)
DD = pd.DataFrame({
    "D1": pd.to_datetime(["2023-12-31", "2024-01-01", "2024-02-29", None, "2024-06-30", "2025-03-15"]),
    "D2": pd.to_datetime(["2024-01-01", "2024-01-01", "2024-03-01", "2024-01-01", "2024-07-01", "2024-03-15"]),
    "Amt": [10.0, 20.0, 30.0, 40.0, 50.0, 60.0],
})


class _T2(dict):
    platform = "tableau"


T2 = _T2({"d": DD})
IDX2 = build_column_index(T2)


def ev2(expr):
    v = evaluate_source(expr, DD, "d", IDX2)
    return None if v is None else float(v)


def test_year_month_day_quarter_and_datepart():
    assert close(ev2("SUM(IF YEAR([D1]) = 2024 THEN [Amt] END)"), DD.Amt[DD.D1.dt.year == 2024].sum())
    assert close(ev2("SUM(MONTH([D1]))"), DD.D1.dt.month.sum())
    assert close(ev2("SUM(DAY([D1]))"), DD.D1.dt.day.sum())
    assert close(ev2("SUM(QUARTER([D1]))"), DD.D1.dt.quarter.sum())
    assert close(ev2("SUM(DATEPART('month', [D1]))"), DD.D1.dt.month.sum())
    wd = ((DD.D1.dt.dayofweek + 1) % 7 + 1)                                  # Sunday = 1
    assert close(ev2("SUM(DATEPART('weekday', [D1]))"), wd.sum())
    assert wd.iloc[0] == 1                                                    # 2023-12-31 is a Sunday


def test_datediff_counts_boundaries_not_elapsed_time():
    assert close(ev2("SUM(DATEDIFF('day', [D1], [D2]))"), (DD.D2 - DD.D1).dt.days.sum())
    assert close(ev2("SUM(DATEDIFF('year', [D1], [D2]))"), (DD.D2.dt.year - DD.D1.dt.year).sum())   # 2023-12-31 -> 2024-01-01 = 1
    m = (DD.D2.dt.year * 12 + DD.D2.dt.month) - (DD.D1.dt.year * 12 + DD.D1.dt.month)
    assert close(ev2("SUM(DATEDIFF('month', [D1], [D2]))"), m.sum())
    q = (DD.D2.dt.year * 4 + DD.D2.dt.quarter) - (DD.D1.dt.year * 4 + DD.D1.dt.quarter)
    assert close(ev2("SUM(DATEDIFF('quarter', [D1], [D2]))"), q.sum())


def test_date_dax_and_blocked_cases():
    d = translate("SUM(DATEDIFF('month', [D1], [D2]))", T2, IDX2).dax
    assert "DATEDIFF(" in d and ", MONTH)" in d and balanced(d)
    assert "YEAR(" in translate("SUM(IF YEAR([D1]) = 2024 THEN [Amt] END)", T2, IDX2).dax
    for bad in ("SUM(DATEDIFF([D1], [D2]))", "SUM(DATEDIFF('hour', [D1], [D2]))"):
        with pytest.raises(Unsupported):
            translate(bad, T2, IDX2)
    with pytest.raises(Unsupported):
        translate("SUM(IF [D1] > #2024-01-01# THEN [Amt] END)", T2, IDX2)
