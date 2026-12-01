"""Stage 5 three-way parity on Tableau data, with a SIMULATED Power BI result (no Desktop needed).

Power BI values here are computed independently with pandas, not through the app's translator.
Proves: row-count integrity passes, matching totals PASS against an approved oracle, a wrong
Power BI number FAILS, untranslatable calcs are BLOCKED (never guessed), and no oracle = never PASS.
Run: python -m pytest tests/test_tableau_parity.py -q
"""
import json
from pathlib import Path
from types import SimpleNamespace

from app.desktop.plan import build_plan
from app.desktop.results import SCHEMA, compare_metrics, validate_payload
from app.desktop.settings import load_settings
from app.powerbi.source_data import load_source_tables
from app.powerbi.translator import build_column_index
from app.services.tableau_service import extract_twb_metadata, store_source_tableau_default

FIX = Path(__file__).parent / "fixtures"
EXPECTED = json.loads((FIX / "expected_values.json").read_text())


def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSUREBI_AUTO_MEASURES", "0")
    monkeypatch.setenv("ASSUREBI_SOURCE_STORE", str(tmp_path / "store"))
    monkeypatch.setenv("ASSUREBI_SOURCE_DATA_DIR", str(tmp_path / "none"))
    raw = (FIX / "Sales_Overview.twbx").read_bytes()
    items = [SimpleNamespace(**d) for d in extract_twb_metadata(raw, "Sales_Overview.twbx")]
    store_source_tableau_default(raw, "Sales_Overview.twbx", "t", "a", "s")
    s = load_settings()
    src = load_source_tables(s, "t", "a", "s", ["orders"])
    plan, _ = build_plan(s, items, src)
    return s, plan, src


def _fake_powerbi(plan, df, sales_bump=0.0):
    """What Power BI Desktop would return, computed independently from the raw rows."""
    vals = {"Total Sales": df.Sales.sum() + sales_bump, "Profit Ratio": df.Profit.sum() / df.Sales.sum()}
    qs = []
    for q in plan["queries"]:
        if q["kind"] == "table_rows":
            rows = [{"[Rows]": str(len(df))}]
        else:
            rows = [{f"[{q['measure']}]": repr(float(vals[q["measure"]]))}]
        qs.append({"name": q["name"], "status": "OK", "rows": rows})
    return {"schema": SCHEMA, "run_id": "r1", "queries": qs}


def _oracle(plan):
    ov = {"Total Sales": EXPECTED["Total Sales"], "Profit Ratio": EXPECTED["Profit Ratio"]}
    return {q["name"]: [{f"[{q['measure']}]": str(ov[q["measure"]])}]
            for q in plan["queries"] if q["kind"] == "measure_total"}


def _ometa(plan):
    """The KPI owner's approved tolerance (0.01 %) per query. Without it, agreement is only INCONCLUSIVE."""
    return {"version": "t1", "tolerance_by_query": {
        q["name"]: "0.01" for q in plan["queries"] if q["kind"] == "measure_total"}}


def _by_item(records):
    return {(r["item"], r["qkind"]): r["status"] for r in records}


def test_matching_values_with_oracle_pass(tmp_path, monkeypatch):
    s, plan, src = _env(tmp_path, monkeypatch)
    pay = _fake_powerbi(plan, src.tables["orders"])
    validate_payload(pay, "r1")
    recs = compare_metrics(s, plan, src.tables, build_column_index(src.tables), pay, _oracle(plan), _ometa(plan))
    st = _by_item(recs)
    assert st[("orders", "table_rows")] == "PASS"
    assert st[("Total Sales", "measure_total")] == "PASS"
    assert st[("Profit Ratio", "measure_total")] == "PASS"


def test_wrong_powerbi_number_fails(tmp_path, monkeypatch):
    s, plan, src = _env(tmp_path, monkeypatch)
    pay = _fake_powerbi(plan, src.tables["orders"], sales_bump=100.0)
    recs = compare_metrics(s, plan, src.tables, build_column_index(src.tables), pay, _oracle(plan), _ometa(plan))
    st = _by_item(recs)
    assert st[("Total Sales", "measure_total")] == "FAIL"
    assert st[("Profit Ratio", "measure_total")] == "PASS"      # an unrelated metric is unaffected


def test_untranslatable_calcs_are_blocked_not_guessed(tmp_path, monkeypatch):
    s, plan, src = _env(tmp_path, monkeypatch)
    pay = _fake_powerbi(plan, src.tables["orders"])
    recs = compare_metrics(s, plan, src.tables, build_column_index(src.tables), pay, _oracle(plan), _ometa(plan))
    blocked = {r["item"] for r in recs if r["status"] == "BLOCKED"}
    assert {"Regional Sales (FIXED)", "Order Sales (INCLUDE)", "Sales Share Excl Region",
            "Selected Metric"} <= blocked


def test_agreement_without_approved_tolerance_is_inconclusive(tmp_path, monkeypatch):
    s, plan, src = _env(tmp_path, monkeypatch)
    pay = _fake_powerbi(plan, src.tables["orders"])
    recs = compare_metrics(s, plan, src.tables, build_column_index(src.tables), pay, _oracle(plan), {"version": "t1"})
    st = _by_item(recs)
    assert st[("Total Sales", "measure_total")] == "INCONCLUSIVE"


def test_without_an_oracle_nothing_can_pass_kpi(tmp_path, monkeypatch):
    s, plan, src = _env(tmp_path, monkeypatch)
    pay = _fake_powerbi(plan, src.tables["orders"])
    recs = compare_metrics(s, plan, src.tables, build_column_index(src.tables), pay, None, {})
    kpi = [r for r in recs if r["qkind"] == "measure_total"]
    assert kpi and all(r["status"] != "PASS" for r in kpi)
