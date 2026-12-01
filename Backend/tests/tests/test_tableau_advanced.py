"""Advanced Tableau calculations end to end (extractor -> inlining -> plan -> parity -> journeys), offline.
Power BI values are simulated with INDEPENDENT pandas maths, never through the app's engine.
Run: python -m pytest tests/test_tableau_advanced.py -q
"""
from pathlib import Path
from types import SimpleNamespace

from app.desktop import journey_def as JD
from app.desktop.plan import build_plan
from app.desktop.results import SCHEMA, compare_metrics, replay_journeys
from app.desktop.settings import load_settings
from app.powerbi.source_data import load_source_tables
from app.powerbi.tableau_filters import parse_tableau_filters
from app.powerbi.tableau_prepare import prepare_items
from app.powerbi.translator import build_column_index
from app.services.tableau_service import extract_twb_metadata, store_source_tableau_default

FIX = Path(__file__).parent / "fixtures"
NAME = "Advanced_Calcs.twbx"
TRANSLATED = {"Consumer Sales", "Profitable Sales", "Avg Regional Sales (FIXED)", "High Margin Sales",
              "Selected Metric", "Net Margin", "Order Sales (INCLUDE)"}


def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSUREBI_AUTO_MEASURES", "0")
    monkeypatch.setenv("ASSUREBI_SOURCE_STORE", str(tmp_path / "store"))
    monkeypatch.setenv("ASSUREBI_SOURCE_DATA_DIR", str(tmp_path / "none"))
    raw = (FIX / NAME).read_bytes()
    inv = [SimpleNamespace(**d) for d in extract_twb_metadata(raw, NAME)]
    store_source_tableau_default(raw, NAME, "t", "a", "s")
    s = load_settings()
    items = [i for i in prepare_items(inv) if i.type in ("table", "calculation")]      # exactly what the build stage does
    src = load_source_tables(s, "t", "a", "s", [i.name for i in items if i.type == "table"])
    return s, inv, items, src, raw


def _truth(df, name, d):
    """Independent pandas definition of every translated measure, over the (filtered) rows d."""
    # Tableau Desktop shows AVG({FIXED [Region]: SUM([Sales])}) = the plain average of the region totals
    full_region = df.groupby("Region", dropna=False).Sales.sum().mean()
    cons = d.loc[d.Segment == "Consumer", "Sales"].sum()
    return {
        "Consumer Sales": cons,
        "Profitable Sales": d.loc[d.Profit > 0, "Sales"].sum(),
        "Avg Regional Sales (FIXED)": full_region,     # FIXED ignores the filters
        "High Margin Sales": d.loc[(d.Profit / d.Sales) > 0.1, "Sales"].sum(),
        "Selected Metric": cons,                                          # parameter = 'Sales'
        "Net Margin": d.Profit.sum() / d.Sales.sum(),
        # INCLUDE respects the filters (unlike FIXED); one value per order, an all-null order has no value
        "Order Sales (INCLUDE)": d.groupby("Order ID").Sales.sum(min_count=1).mean(),
    }[name]


def test_references_are_readable_and_inlined(tmp_path, monkeypatch):
    s, inv, items, src, raw = _env(tmp_path, monkeypatch)
    sel_raw = next(i for i in inv if i.name == "Selected Metric").expressionOrCode
    assert "[Consumer Sales]" in sel_raw and "[Parameters].[Metric Selector]" in sel_raw      # captions, not internal names
    sel = next(i for i in items if i.name == "Selected Metric").expressionOrCode
    assert "[Consumer Sales]" not in sel and "Parameters" not in sel and "'Consumer'" in sel  # fully self-contained


def test_plan_translates_the_advanced_calculations(tmp_path, monkeypatch):
    s, inv, items, src, raw = _env(tmp_path, monkeypatch)
    plan, _ = build_plan(s, items, src)
    got = {m["itemName"]: m for m in plan["measures"]}
    assert set(got) == TRANSLATED
    assert got["Avg Regional Sales (FIXED)"]["dax"] == "AVERAGEX(SUMMARIZE(ALL('orders'), 'orders'[Region]), CALCULATE(SUM('orders'[Sales]), ALLEXCEPT('orders', 'orders'[Region])))"
    assert got["Consumer Sales"]["dax"].startswith("SUMX('orders', IF(")
    blocked = {b["itemName"]: b["reason"] for b in plan["blocked"] if b["kind"] == "calculation"}
    assert blocked == {}
    assert got["Order Sales (INCLUDE)"]["dax"] == ("AVERAGEX(SUMMARIZE('orders', 'orders'[Order ID]), "
                                                   "CALCULATE(SUM('orders'[Sales])))")
    # the table calculation is a 'script' item: not planned as a measure, still visible in the inventory
    assert any(i.name == "Running Sales" and i.type == "script" for i in inv)


def test_source_side_values_equal_independent_maths(tmp_path, monkeypatch):
    from app.powerbi.translator import evaluate_source
    s, inv, items, src, raw = _env(tmp_path, monkeypatch)
    plan, _ = build_plan(s, items, src)
    df, idx = src.tables["orders"], build_column_index(src.tables)
    for m in plan["measures"]:
        got = float(evaluate_source(m["expression"], df, "orders", idx))
        assert abs(got - float(_truth(df, m["itemName"], df))) < 1e-6, m["itemName"]


def _desktop(plan, df, bump=None):
    qs = []
    for q in plan["queries"]:
        if q["kind"] == "table_rows":
            rows = [{"[Rows]": str(len(df))}]
        else:
            v = float(_truth(df, q["item_name"], df)) + (100 if bump == q["item_name"] else 0)
            rows = [{f"[{q['measure']}]": repr(v)}]
        qs.append({"name": q["name"], "status": "OK", "rows": rows})
    return {"schema": SCHEMA, "run_id": "r", "queries": qs, "journeys": []}


def test_parity_passes_and_catches_a_wrong_lod_value(tmp_path, monkeypatch):
    s, inv, items, src, raw = _env(tmp_path, monkeypatch)
    plan, _ = build_plan(s, items, src)
    df, idx = src.tables["orders"], build_column_index(src.tables)
    meas = [q for q in plan["queries"] if q["kind"] == "measure_total"]
    oracle = {q["name"]: [{f"[{q['measure']}]": repr(float(_truth(df, q["item_name"], df)))}] for q in meas}
    meta = {"version": "t1", "tolerance_by_query": {q["name"]: "0.01" for q in meas}}
    ok = {(r["item"], r["qkind"]): r["status"] for r in compare_metrics(s, plan, src.tables, idx, _desktop(plan, df), oracle, meta)}
    for name in TRANSLATED:
        assert ok[(name, "measure_total")] == "PASS", name
    bad = {(r["item"], r["qkind"]): r["status"] for r in compare_metrics(
        s, plan, src.tables, idx, _desktop(plan, df, bump="Avg Regional Sales (FIXED)"), oracle, meta)}
    assert bad[("Avg Regional Sales (FIXED)", "measure_total")] == "FAIL"
    assert bad[("Consumer Sales", "measure_total")] == "PASS"
    assert bad[("Order Sales (INCLUDE)", "measure_total")] == "PASS"


def _journeys(plan, df, bump_step=None, bump_metric=None):
    out = []
    for j in plan["journeys"]:
        steps = []
        for st in j["steps"]:
            d = df
            for f in st["filters"]:
                d = d[d[f["col"]] == f["value"]]
            row = {}
            for m in st["measures"]:
                v = float(_truth(df, m["measure"], d))
                if bump_step == st["step_number"] and bump_metric == m["measure"]:
                    v += 100
                row[f"[{m['measure']}]"] = repr(v)
            steps.append({"step_number": st["step_number"], "status": "OK", "rows": [row]})
        out.append({"journey_id": j["id"], "steps": steps})
    return out


def test_journeys_hold_for_lod_and_conditionals_under_filters(tmp_path, monkeypatch):
    s, inv, items, src, raw = _env(tmp_path, monkeypatch)
    plan0, _ = build_plan(s, items, src)
    defined, _ = JD.from_dxp_filters(parse_tableau_filters(raw, NAME), src.tables, plan0["measures"])
    plan, _ = build_plan(s, items, src, defined)
    df, idx = src.tables["orders"], build_column_index(src.tables)
    jo = {}
    for j in plan["journeys"]:
        for st in j["steps"]:
            d = df
            for f in st["filters"]:
                d = d[d[f["col"]] == f["value"]]
            for m in st["measures"]:
                jo[f"{j['id']}|{st['step_number']}|{m['metric_id']}"] = {
                    "expected_value": repr(float(_truth(df, m["measure"], d))), "tolerance_pct": "0.01"}
    meta = {"approval_ref": "AP-1", "version": 1}
    n = len(plan["journeys"][0]["steps"])
    good = {"schema": SCHEMA, "run_id": "r", "queries": [], "journeys": _journeys(plan, df)}
    r = replay_journeys(s, "r", plan, src.tables, idx, good, None, {}, jo, meta, spotfire_sheet=None, require_results=False)
    assert r["verdict"]["failed_steps"] == 0 and r["verdict"]["passed_steps"] == n and n >= 3
    wrong = {"schema": SCHEMA, "run_id": "r", "queries": [], "journeys": _journeys(plan, df, 2, "Avg Regional Sales (FIXED)")}
    r2 = replay_journeys(s, "r", plan, src.tables, idx, wrong, None, {}, jo, meta, spotfire_sheet=None, require_results=False)
    assert r2["verdict"]["failed_steps"] == 1


# ---------------------------------------------------------------- Tableau-side evidence (values read IN Tableau)
def test_results_template_roundtrip_supplies_tableau_values(tmp_path, monkeypatch):
    import json
    from app.desktop import spotfire_sheet as SS
    from app.desktop import tableau_sheet as TS
    monkeypatch.setenv("ASSUREBI_SPOTFIRE_INBOX", str(tmp_path / "inbox"))
    (tmp_path / "inbox").mkdir()
    s, inv, items, src, raw = _env(tmp_path, monkeypatch)
    plan0, _ = build_plan(s, items, src)
    defined, _ = JD.from_dxp_filters(parse_tableau_filters(raw, NAME), src.tables, plan0["measures"])
    plan, _ = build_plan(s, items, src, defined)
    df, idx = src.tables["orders"], build_column_index(src.tables)

    doc = json.loads(TS.template_bytes("run-T1", plan))
    assert doc["run_id"] == "run-T1" and all(v["value"] is None for v in doc["values"])
    n_rows = len(SS.plan_rows(plan))
    assert len(doc["values"]) == n_rows and n_rows > 0

    def fill(wrong_key=None):
        d = json.loads(json.dumps(doc))
        for row, pr in zip(d["values"], SS.plan_rows(plan)):
            sub = df
            for f in pr["filter_defs"]:
                sub = sub[sub[f["col"]] == f["value"]]
            v = float(_truth(df, pr["measure"], sub))        # what a person would read in Tableau
            row["value"] = str(v + (100 if row["key"] == wrong_key else 0))
        return d

    (tmp_path / "inbox" / "Tableau_Results_run-T1.json").write_text(json.dumps(fill()))
    sheet = SS.load_values("run-T1", plan)
    assert sheet and sheet["filled"] == sheet["total"] == n_rows and not sheet["problems"]

    jo = {}
    for j in plan["journeys"]:
        for st in j["steps"]:
            sub = df
            for f in st["filters"]:
                sub = sub[sub[f["col"]] == f["value"]]
            for m in st["measures"]:
                jo[f"{j['id']}|{st['step_number']}|{m['metric_id']}"] = {
                    "expected_value": repr(float(_truth(df, m["measure"], sub))), "tolerance_pct": "0.01"}
    payload = {"schema": SCHEMA, "run_id": "r", "queries": [], "journeys": _journeys(plan, df)}
    meta = {"approval_ref": "AP-1", "version": 1}
    ok = replay_journeys(s, "r", plan, src.tables, idx, payload, None, {}, jo, meta, spotfire_sheet=sheet, require_results=True)
    assert ok["verdict"]["failed_steps"] == 0 and ok["spotfire_value_sources"]["results"] == n_rows

    # a person mistypes one Tableau value: it must surface (Power BI still matches the approved value, so the
    # step is flagged as a POSSIBLE SOURCE DEFECT for the business owner to confirm), never hidden
    bad_key = SS.plan_rows(plan)[3]["key"]
    (tmp_path / "inbox" / "Tableau_Results_run-T1.json").write_text(json.dumps(fill(bad_key)))
    sheet2 = SS.load_values("run-T1", plan)
    bad = replay_journeys(s, "r", plan, src.tables, idx, payload, None, {}, jo, meta, spotfire_sheet=sheet2, require_results=True)
    assert bad["verdict"]["failed_steps"] == 0 and bad["verdict"]["inconclusive_steps"] == 1
    flagged = [m for st in bad["steps"] for m in st.get("metrics", []) if m.get("status") != "PASS"]
    assert len(flagged) == 1 and flagged[0]["classification"] == "POSSIBLE_SOURCE_DEFECT"

    # with require_results and no file, nothing is guessed
    none = replay_journeys(s, "r", plan, src.tables, idx, payload, None, {}, jo, meta, spotfire_sheet=None, require_results=True)
    assert none["spotfire_value_sources"]["missing"] == n_rows
