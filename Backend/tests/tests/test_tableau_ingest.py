"""Tableau ingest tests (no database, no network).

Run from Backend/:   python -m pytest tests/test_tableau_ingest.py -q
"""
import collections
import os
import zipfile
import io
from pathlib import Path

import pytest

from app.services.source_extract import (
    UnsupportedSourceFile, detect_platform, extract_source_metadata)
from app.services.tableau_service import TableauExtractError, extract_twb_metadata

FIX = Path(__file__).parent / "fixtures"


def _load(name):
    return (FIX / name).read_bytes()


def test_detect_platform():
    assert detect_platform("a.DXP") == "spotfire"
    assert detect_platform("a.twb") == "tableau"
    assert detect_platform("a.TWBX") == "tableau"
    with pytest.raises(UnsupportedSourceFile):
        detect_platform("a.pbix")


@pytest.mark.parametrize("fn", ["Sales_Overview.twb", "Sales_Overview.twbx"])
def test_inventory_counts_match_sample(fn):
    platform, items = extract_source_metadata(_load(fn), fn)
    assert platform == "tableau"
    counts = collections.Counter(i["type"] for i in items)
    # lowercase ObjectType values, same as the Spotfire extractor
    assert counts == {"table": 1, "column": 8, "data_connection": 1, "filter": 1, "calculation": 6, "script": 2,
                      "parameter": 2, "visual": 4}


def test_twb_and_twbx_give_same_items():
    a = extract_twb_metadata(_load("Sales_Overview.twb"), "Sales_Overview.twb")
    b = extract_twb_metadata(_load("Sales_Overview.twbx"), "Sales_Overview.twbx")
    strip = lambda items: sorted((i["name"], i["type"], i["subType"], i["expressionOrCode"]) for i in items)
    assert strip(a) == strip(b)


def test_lod_and_table_calc_classification():
    items = {i["name"]: i for i in extract_twb_metadata(_load("Sales_Overview.twb"), "s.twb")}
    assert items["Regional Sales (FIXED)"]["subType"] == "Tableau LOD FIXED"
    assert items["Order Sales (INCLUDE)"]["subType"] == "Tableau LOD INCLUDE"
    assert items["Sales Share Excl Region"]["subType"] == "Tableau LOD EXCLUDE"
    assert items["Running Sales"]["type"] == "script" and items["Running Sales"]["subType"] == "Tableau Table Calc"
    assert items["Top N Flag"]["type"] == "script"
    assert items["Selected Metric"]["subType"] == "Tableau Parameter-Driven"
    assert items["Total Sales"]["subType"] == "Tableau Aggregate"


def test_item_shape_matches_dxp_items():
    # same keys the Spotfire extractor returns, so save_inventory accepts them
    keys = {"id", "name", "type", "subType", "sourceContainer", "sourceLocator", "persistedObjectId",
            "expressionOrCode", "complexityScore", "upstreamCount", "downstreamCount",
            "upstreamDependencies", "downstreamDependencies", "notes"}
    for it in extract_twb_metadata(_load("Sales_Overview.twb"), "s.twb"):
        assert set(it) == keys
        assert isinstance(it["complexityScore"], int)


def test_table_is_named_after_the_physical_table():
    items = extract_twb_metadata(_load("Sales_Overview.twb"), "s.twb")
    tables = [i for i in items if i["type"] == "table"]
    assert [t["name"] for t in tables] == ["orders"]


def test_types_are_valid_object_types():
    valid = {"table", "calculation", "script", "visual", "parameter", "column", "data_connection", "filter",
             "relationship", "action"}
    assert {i["type"] for i in extract_twb_metadata(_load("Sales_Overview.twb"), "s.twb")} <= valid


def test_dependencies_are_object_ids_with_counts():
    items = extract_twb_metadata(_load("Sales_Overview.twb"), "s.twb")
    by_id = {i["id"]: i for i in items}
    for it in items:
        assert all(d in by_id for d in it["upstreamDependencies"] + it["downstreamDependencies"])
        assert it["upstreamCount"] == len(it["upstreamDependencies"])
        assert it["downstreamCount"] == len(it["downstreamDependencies"])
    dash = next(i for i in items if i["subType"] == "Tableau Dashboard")
    assert {by_id[d]["name"] for d in dash["upstreamDependencies"]} == {"Sales by Region", "Profit Trend", "Category Mix"}
    sheet = next(i for i in items if i["name"] == "Sales by Region")
    assert dash["id"] in sheet["downstreamDependencies"]


def test_ids_stable_and_unique():
    a = extract_twb_metadata(_load("Sales_Overview.twb"), "s.twb")
    b = extract_twb_metadata(_load("Sales_Overview.twb"), "s.twb")
    assert [i["id"] for i in a] == [i["id"] for i in b]
    assert len({i["id"] for i in a}) == len(a)


def test_bad_inputs_raise_clear_errors():
    with pytest.raises(TableauExtractError):
        extract_twb_metadata(b"not xml at all", "x.twb")
    with pytest.raises(TableauExtractError):
        extract_twb_metadata(b"not a zip", "x.twbx")
    empty = io.BytesIO()
    with zipfile.ZipFile(empty, "w") as z:
        z.writestr("readme.txt", "no workbook here")
    with pytest.raises(TableauExtractError):
        extract_twb_metadata(empty.getvalue(), "x.twbx")
    with pytest.raises(TableauExtractError):
        extract_twb_metadata(b"<workbook/>", "x.csv")


def test_store_keeps_twbx(tmp_path, monkeypatch):
    pytest.importorskip("pandas")
    monkeypatch.setenv("ASSUREBI_SOURCE_STORE", str(tmp_path))
    from app.services.tableau_service import store_source_tableau_default
    p = store_source_tableau_default(b"abc", "Sales_Overview.twbx", "t1", "app1", "snap1")
    assert p.name == "snap1.twbx" and p.read_bytes() == b"abc"
