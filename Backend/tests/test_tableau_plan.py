"""Tableau data loading + measure planning, offline (no DB, no Power BI).
Run: python -m pytest tests/test_tableau_plan.py -q
Source of truth for numbers: tests/fixtures/expected_values.json (independent pandas oracle).
"""
import json
from pathlib import Path
from types import SimpleNamespace

from app.desktop.plan import build_plan
from app.desktop.settings import load_settings
from app.powerbi.source_data import load_source_tables
from app.powerbi.translator import Unsupported, build_column_index, evaluate_source, translate
from app.services.tableau_service import extract_twb_metadata, store_source_tableau_default

FIX = Path(__file__).parent / "fixtures"
EXPECTED = json.loads((FIX / "expected_values.json").read_text())


def _setup(tmp_path, monkeypatch, name="Sales_Overview.twbx"):
    monkeypatch.setenv("ASSUREBI_SOURCE_STORE", str(tmp_path / "store"))
    monkeypatch.setenv("ASSUREBI_SOURCE_DATA_DIR", str(tmp_path / "no_such_dir"))
    raw = (FIX / name).read_bytes()
    items = [SimpleNamespace(**d) for d in extract_twb_metadata(raw, name)]
    store_source_tableau_default(raw, name, "t1", "app1", "snap1")
    s = load_settings()
    tnames = [i.name for i in items if i.type == "table"]
    return s, items, load_source_tables(s, "t1", "app1", "snap1", tnames)


def test_twbx_rows_are_loaded(tmp_path, monkeypatch):
    s, items, src = _setup(tmp_path, monkeypatch)
    assert list(src.tables) == ["orders"] and not src.missing
    assert len(src.tables["orders"]) == 60
    assert src.provenance["orders"].startswith("twbx:")


def test_twb_without_data_is_reported_missing(tmp_path, monkeypatch):
    s, items, src = _setup(tmp_path, monkeypatch, "Sales_Overview.twb")
    assert not src.tables and "orders" in src.missing and ".twbx" in src.missing["orders"]


def test_source_side_values_match_independent_oracle(tmp_path, monkeypatch):
    s, items, src = _setup(tmp_path, monkeypatch)
    idx = build_column_index(src.tables)
    df = src.tables["orders"]
    total = evaluate_source("SUM([Sales])", df, "orders", idx)
    assert round(float(total), 2) == EXPECTED["Total Sales"]
    ratio = evaluate_source("SUM([Profit]) / SUM([Sales])", df, "orders", idx)
    assert round(float(ratio), 6) == EXPECTED["Profit Ratio"]


def test_countd_translates_like_distinctcount(tmp_path, monkeypatch):
    s, items, src = _setup(tmp_path, monkeypatch)
    idx = build_column_index(src.tables)
    tr = translate("COUNTD([Order ID])", src.tables, idx)
    assert "DISTINCTCOUNTNOBLANK" in tr.dax
    assert int(evaluate_source("COUNTD([Order ID])", src.tables["orders"], "orders", idx)) == 60


def test_plan_translates_aggregates_and_blocks_the_rest(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSUREBI_AUTO_MEASURES", "0")
    s, items, src = _setup(tmp_path, monkeypatch)
    plan, measures = build_plan(s, items, src)
    names = {m["itemName"] for m in plan["measures"]}
    assert names == {"Total Sales", "Profit Ratio"}
    blocked = {b["itemName"]: b["reason"] for b in plan["blocked"] if b["kind"] == "calculation"}
    # honest: LOD, INCLUDE/EXCLUDE and parameter-driven calcs are NOT translated or guessed
    assert {"Regional Sales (FIXED)", "Order Sales (INCLUDE)", "Sales Share Excl Region",
            "Selected Metric"} <= set(blocked)
    dax = {m["itemName"]: m["dax"] for m in plan["measures"]}
    assert dax["Total Sales"] == "SUM('orders'[Sales])"
    assert plan["rowCounts"] == {"orders": 60}
    assert plan["queries"], "queries for the Power BI side must be planned"


def test_spotfire_syntax_still_translates_and_unsupported_still_blocks():
    import pandas as pd
    df = pd.DataFrame({"a": [1, 2, 3], "b": [10, 20, 30], "k": ["x", "y", "x"]})
    t = {"T": df}
    idx = build_column_index(t)
    assert translate("Sum([a]) / Avg([b])", t, idx).dax == "SUM('T'[a]) / AVERAGE('T'[b])"
    assert int(evaluate_source("DistinctCount([k])", df, "T", idx)) == 2
    for bad in ("Sum([a]) OVER (AllPrevious([k]))", "If([a]>1,1,0)"):
        try:
            translate(bad, t, idx)
            raise AssertionError("should have been unsupported")
        except Unsupported:
            pass
