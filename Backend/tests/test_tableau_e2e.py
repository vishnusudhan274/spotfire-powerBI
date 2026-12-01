"""Tableau end to end WITHOUT Power BI Desktop: package build, visuals, Tableau filters -> journeys,
journey replay with a simulated Desktop result. Run: python -m pytest tests/test_tableau_e2e.py -q
Power BI values are computed independently with pandas (not through the app's translator).
"""
import json
from pathlib import Path
from types import SimpleNamespace

from app.desktop import journey_def as JD
from app.desktop.pbip import build_package
from app.desktop.plan import build_plan
from app.desktop.results import SCHEMA, replay_journeys
from app.desktop.settings import load_settings
from app.powerbi.source_data import load_source_tables
from app.powerbi.tableau_filters import parse_tableau_filters
from app.powerbi.tableau_visuals import conversion_report, tableau_visuals
from app.powerbi.translator import build_column_index
from app.services.tableau_service import extract_twb_metadata, store_source_tableau_default

FIX = Path(__file__).parent / "fixtures"
NAME = "Sales_Overview.twbx"


def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSUREBI_AUTO_MEASURES", "0")
    monkeypatch.setenv("ASSUREBI_SOURCE_STORE", str(tmp_path / "store"))
    monkeypatch.setenv("ASSUREBI_SOURCE_DATA_DIR", str(tmp_path / "none"))
    raw = (FIX / NAME).read_bytes()
    items = [SimpleNamespace(**d) for d in extract_twb_metadata(raw, NAME)]
    store_source_tableau_default(raw, NAME, "t", "a", "s")
    s = load_settings()
    src = load_source_tables(s, "t", "a", "s", ["orders"])
    return s, items, src, raw


def test_tableau_filters_are_read():
    f = parse_tableau_filters((FIX / NAME).read_bytes(), NAME)
    cols = {x["column"]: x["kind"] for x in f["filters"]}
    assert cols == {"Segment": "item", "Category": "item"}      # worksheet filter + dashboard quick filter


def test_worksheets_become_power_bi_visuals_on_a_dashboard_page(tmp_path, monkeypatch):
    s, items, src, raw = _env(tmp_path, monkeypatch)
    vs = {v["title"]: v for v in tableau_visuals(raw, NAME, src.tables)}
    assert set(vs) == {"Sales by Region", "Profit Trend", "Category Mix", "Category"}      # + the quick filter as a slicer
    assert vs["Category"]["target"] == "slicer"
    assert vs["Sales by Region"]["target"] == "clusteredBarChart"            # dimension on rows, measure on columns = horizontal
    assert vs["Sales by Region"]["filters"] == [{"column": "Segment", "kind": "in", "values": ["Consumer"]}]
    assert vs["Sales by Region"]["bindings"] == {"Category": [{"column": "Region", "agg": None}],
                                                 "Y": [{"column": "Sales", "agg": 0}]}
    assert vs["Profit Trend"]["target"] == "lineChart"
    assert vs["Profit Trend"]["bindings"]["Y"] == [{"column": "Profit", "agg": 0}]
    assert vs["Category Mix"]["target"] == "pieChart"
    assert vs["Category Mix"]["bindings"] == {"Category": [{"column": "Category", "agg": None}],
                                              "Y": [{"column": "Sales", "agg": 0}]}
    assert all(v["page_title"] == "Sales Overview" and v["bounds"] for v in vs.values())
    assert "Tableau worksheets" in conversion_report(list(vs.values()))


def test_unmappable_worksheet_is_reported_not_guessed(tmp_path, monkeypatch):
    s, items, src, raw = _env(tmp_path, monkeypatch)
    xml = (FIX / "Sales_Overview.twb").read_text().replace("<mark class='Line' />", "<mark class='Circle' />")
    vs = {v["title"]: v for v in tableau_visuals(xml.encode(), "x.twb", src.tables)}
    assert vs["Profit Trend"]["status"] == "NOT_CONVERTED" and "Circle" in " ".join(vs["Profit Trend"]["notes"])


def test_full_package_builds_for_tableau_data(tmp_path, monkeypatch):
    s, items, src, raw = _env(tmp_path, monkeypatch)
    plan, measures = build_plan(s, items, src)
    plan["sourcePlatform"] = "tableau"
    plan["visuals"] = tableau_visuals(raw, NAME, src.tables)
    files = build_package(s, run_id="run1", name="AssureBI-test", tables=src.tables, measures=measures,
                          plan=plan, token="tok", server_url="http://127.0.0.1:8000", tenant_id="t", visuals=True)
    names = set(files)
    assert "AssureBI-test.pbip" in names
    assert any(n.startswith("AssureBI-test.SemanticModel/") and "orders" in n for n in names)
    pages = [n for n in names if n.endswith("/page.json")]
    assert any("spotfire01" in n for n in pages) and any("assurebi01" in n for n in pages)   # dashboard page + Validation page
    assert any("/visuals/tbl_sales_overview_sales_by_region_" in n for n in names)
    assert files["assurebi/visual_conversion.txt"].startswith("Tableau worksheets")
    q = json.loads(files["assurebi/validation_queries.json"])["queries"]
    assert any(x["kind"] == "table_rows" and x["expected_rows"] == 60 for x in q)


def _fake_desktop_journeys(plan, df, bump_step=None):
    """What Power BI Desktop would return for each journey step, computed independently with pandas."""
    out = []
    for j in plan["journeys"]:
        steps = []
        for st in j["steps"]:
            d = df
            for f in st["filters"]:
                assert f["op"] == "eq"
                d = d[d[f["col"]] == f["value"]]
            vals = {"Total Sales": d.Sales.sum(),
                    "Profit Ratio": (d.Profit.sum() / d.Sales.sum()) if len(d) else None}
            if bump_step == st["step_number"]:
                vals["Total Sales"] += 100
            row = {f"[{m['measure']}]": None if vals[m["measure"]] is None else repr(float(vals[m["measure"]]))
                   for m in st["measures"]}
            steps.append({"step_number": st["step_number"], "status": "OK", "rows": [row], "duration_ms": 1})
        out.append({"journey_id": j["id"], "steps": steps})
    return out


def _approved(plan, df):
    """Approved per-step values (Journey Oracle) from an independent pandas calculation."""
    jo = {}
    for j in plan["journeys"]:
        for st in j["steps"]:
            d = df
            for f in st["filters"]:
                d = d[d[f["col"]] == f["value"]]
            for m in st["measures"]:
                v = d.Sales.sum() if m["measure"] == "Total Sales" else d.Profit.sum() / d.Sales.sum()
                jo[f"{j['id']}|{st['step_number']}|{m['metric_id']}"] = {"expected_value": repr(float(v)), "tolerance_pct": "0.01"}
    return jo


def test_journeys_from_tableau_filters_and_replay(tmp_path, monkeypatch):
    s, items, src, raw = _env(tmp_path, monkeypatch)
    plan0, _ = build_plan(s, items, src)
    filt = parse_tableau_filters(raw, NAME)
    defined, notes = JD.from_dxp_filters(filt, src.tables, plan0["measures"])
    assert defined and defined[0]["table"] == "orders"
    plan, _ = build_plan(s, items, src, defined)
    assert plan["journeySource"] == "defined"
    steps = plan["journeys"][0]["steps"]
    assert steps[0]["filters"] == [] and len(steps) >= 3          # open, filter(s), clear
    df, idx = src.tables["orders"], build_column_index(src.tables)
    payload = {"schema": SCHEMA, "run_id": "r1", "queries": [], "journeys": _fake_desktop_journeys(plan, df)}
    jo, meta = _approved(plan, df), {"approval_ref": "AP-1", "version": 1}
    res = replay_journeys(s, "r1", plan, src.tables, idx, payload, None, {}, jo, meta,
                          spotfire_sheet=None, require_results=False)           # Tableau: no Spotfire sheet
    assert res["verdict"]["failed_steps"] == 0 and res["verdict"]["passed_steps"] == len(steps)
    assert res["spotfire_value_sources"]["computed"] > 0 and res["spotfire_value_sources"]["missing"] == 0
    # a wrong Power BI number at step 2 must fail
    bad = {"schema": SCHEMA, "run_id": "r1", "queries": [], "journeys": _fake_desktop_journeys(plan, df, bump_step=2)}
    res2 = replay_journeys(s, "r1", plan, src.tables, idx, bad, None, {}, jo, meta,
                           spotfire_sheet=None, require_results=False)
    assert res2["verdict"]["failed_steps"] >= 1
