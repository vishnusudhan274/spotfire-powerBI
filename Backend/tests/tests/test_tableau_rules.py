"""Tableau assessment rules (no database). Run: python -m pytest tests/test_tableau_rules.py -q"""
from pathlib import Path

from app.models import InventoryItem
from app.rules.base import RuleEngine
from app.rules.catalog import build_default_rule_catalog
from app.services.tableau_service import extract_twb_metadata

FIX = Path(__file__).parent / "fixtures"


def _classify_all():
    eng = RuleEngine(build_default_rule_catalog())
    out = {}
    for d in extract_twb_metadata((FIX / "Sales_Overview.twb").read_bytes(), "Sales_Overview.twb"):
        item = InventoryItem(
            id=d["id"], name=d["name"], type=d["type"], subType=d["subType"],
            sourceContainer=d["sourceContainer"], expressionOrCode=d["expressionOrCode"],
            complexityScore=d["complexityScore"], upstreamCount=0, downstreamCount=0, notes=d["notes"])
        rule, p = eng.classify(item)
        out[d["name"]] = (rule.rule_id if rule else None, p)
    return out


def test_no_tableau_object_falls_through_to_unmatched():
    for name, (rule_id, p) in _classify_all().items():
        assert rule_id is not None and rule_id.startswith("tableau-"), (name, rule_id)


def test_expected_tiers_and_actions():
    r = {k: (v[0], v[1].tier, v[1].proposed_action, v[1].is_blocker) for k, v in _classify_all().items()}
    assert r["orders"][1:] == ("GREEN", "AUTO_TRANSPILE", False)
    assert r["Total Sales"][1:] == ("GREEN", "AUTO_TRANSPILE", False)
    assert r["Profit Ratio"][1:] == ("GREEN", "AUTO_TRANSPILE", False)
    assert r["Regional Sales (FIXED)"][0] == "tableau-lod-fixed-to-calculate-allexcept-v1"
    assert r["Regional Sales (FIXED)"][1] == "AMBER"
    assert r["Order Sales (INCLUDE)"][0] == "tableau-lod-include-to-averagex-v1"
    assert r["Sales Share Excl Region"][0] == "tableau-lod-exclude-to-removefilters-v1"
    assert r["Selected Metric"][0] == "tableau-parameter-calc-review-v1"
    assert r["Top N"][1:] == ("GREEN", "AUTO_TRANSPILE", False)          # range parameter
    assert r["Metric Selector"][1] == "AMBER"                              # list parameter
    assert r["Sales by Region"][1] == "AMBER" and r["Sales Overview"][1] == "AMBER"


def test_table_calcs_running_and_rank_amber_others_red():
    eng = RuleEngine(build_default_rule_catalog())
    def mk(expr):
        return InventoryItem(id="x", name="tc", type="script", subType="Tableau Table Calc",
                             sourceContainer="w.twb", expressionOrCode=expr, complexityScore=5,
                             upstreamCount=0, downstreamCount=0)
    assert eng.classify(mk("RUNNING_SUM(SUM([Sales]))"))[1].tier == "AMBER"
    assert eng.classify(mk("RANK(SUM([Sales]))"))[1].tier == "AMBER"
    red = eng.classify(mk("WINDOW_AVG(SUM([Sales]), -2, 0)"))[1]
    assert red.tier == "RED" and red.is_blocker and red.proposed_action == "MANUAL_REDESIGN"


def test_spotfire_objects_unchanged():
    eng = RuleEngine(build_default_rule_catalog())
    calc = InventoryItem(id="s", name="c", type="calculation", subType="Spotfire Calculation",
                         sourceContainer="AnalysisDocument.xml", expressionOrCode="Sum([a])",
                         complexityScore=2, upstreamCount=0, downstreamCount=0)
    rule, p = eng.classify(calc)
    assert rule.rule_id == "generic-calculation-review-v1" and p.tier == "AMBER"
    tbl = InventoryItem(id="t", name="t", type="table", subType="Spotfire Data Table",
                        sourceContainer="AnalysisDocument.xml", complexityScore=2,
                        upstreamCount=0, downstreamCount=0)
    assert eng.classify(tbl)[0].rule_id == "direct-table-passthrough-v1"
