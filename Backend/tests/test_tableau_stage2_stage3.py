"""Stage 2 (inventory) and Stage 3 (assessment) for Tableau: columns, joins, connections, filters, actions, groups,
bins and sets are extracted, linked to each other, and each gets a Tableau-specific rule (never an unmatched or a
Spotfire-worded one). Workbook generated here, no database.
Run: python -m pytest tests/test_tableau_stage2_stage3.py -q
"""
import collections

from app.models import InventoryItem
from app.rules.base import RuleEngine
from app.rules.catalog import build_default_rule_catalog
from app.services.source_extract import extract_source_metadata

TWB = """<?xml version='1.0'?><workbook><datasources>
<datasource name='federated.1' caption='Sales DB'>
 <connection class='federated'>
  <named-connections><named-connection name='sqlserver.1'><connection class='sqlserver' server='db01' dbname='sales'/></named-connection></named-connections>
  <relation join='left' type='join'>
   <clause type='join'><expression op='='><expression op='[orders].[Customer ID]'/><expression op='[customers].[Customer ID]'/></expression></clause>
   <relation name='orders' table='[dbo].[orders]' type='table'/><relation name='customers' table='[dbo].[customers]' type='table'/>
  </relation>
  <metadata-records>
   <metadata-record class='column'><remote-name>Sales</remote-name><local-name>[Sales]</local-name><parent-name>[orders]</parent-name><local-type>real</local-type></metadata-record>
   <metadata-record class='column'><remote-name>Customer ID</remote-name><local-name>[Customer ID]</local-name><parent-name>[customers]</parent-name><local-type>string</local-type></metadata-record>
  </metadata-records>
 </connection>
 <column datatype='real' name='[Sales Bin]' role='dimension'><calculation class='bin' column='[Sales]' decimals='-1' peg='0' size='100'/></column>
 <column caption='Region Group' datatype='string' name='[Region (group)]' role='dimension'><calculation class='categorical-bin' column='[Region]' new-bin='true'><bin value='"G1"'><value>"East"</value></bin></calculation></column>
 <column caption='Total Sales' datatype='real' name='[Calculation_1]' role='measure'><calculation class='tableau' formula='SUM([Sales])'/></column>
 <group name='[Top Customers]' name-style='unqualified'><groupfilter function='member' member='x'/></group>
</datasource></datasources>
<worksheets>
 <worksheet name='S1'><table><view>
  <filter class='categorical' column='[federated.1].[none:Segment:nk]'><groupfilter function='member' member='&quot;Consumer&quot;'/></filter>
  <filter class='quantitative' column='[federated.1].[sum:Sales:qk]'><min>1</min><max>9</max></filter>
  <filter class='categorical' column='[federated.1].[none:Region:nk]' context='true'><groupfilter function='member' member='&quot;East&quot;'/></filter>
  <filter class='categorical' column='[federated.1].[none:Customer ID:nk]'><groupfilter function='end' count='5' end='top'/></filter>
 </view><panes><pane><mark class='Bar'/></pane></panes><rows/><cols/></table></worksheet>
</worksheets>
<dashboards><dashboard name='D'><zones><zone name='S1' x='0' y='0' w='100000' h='100000'/></zones></dashboard></dashboards>
<actions><action caption='Pick region' name='[Action1]'><source type='sheet' worksheet='S1'/><command command='tsc:tsl-filter'/></action>
<action caption='Open site' name='[Action2]'><command command='tsl:url'/></action></actions>
</workbook>""".encode()


def _items():
    p, items = extract_source_metadata(TWB, "w.twb")
    assert p == "tableau"
    return items


def _by(items, t):
    return [i for i in items if i["type"] == t]


def test_every_new_object_kind_is_extracted():
    c = collections.Counter(i["type"] for i in _items())
    assert c["table"] == 2 and c["column"] >= 2 and c["relationship"] == 1 and c["data_connection"] == 1
    assert c["filter"] == 4 and c["action"] == 2
    subs = {i["subType"] for i in _items()}
    assert {"Tableau Group", "Tableau Bin", "Tableau Set", "Tableau Join (left)", "Tableau Connection (sqlserver)",
            "Tableau Action (filter)", "Tableau Action (url)"} <= subs
    assert {"Tableau Filter (categorical)", "Tableau Filter (range)", "Tableau Filter (context)",
            "Tableau Filter (top N)"} <= subs


def test_groups_and_bins_are_not_mistaken_for_empty_formulas():
    items = _items()
    assert not [i for i in items if i["subType"] == "Tableau Row-Level" and not i["expressionOrCode"]]
    assert {i["name"] for i in items if i["subType"] in ("Tableau Group", "Tableau Bin")} >= {"Region Group"}


def test_columns_point_at_their_table_and_the_join_at_both_tables():
    items = _items()
    tid = {i["name"]: i["id"] for i in _by(items, "table")}
    col = next(i for i in _by(items, "column") if i["name"] == "Sales")
    assert col["upstreamDependencies"] == [tid["orders"]] and col["sourceContainer"] == "orders"
    join = _by(items, "relationship")[0]
    assert set(join["upstreamDependencies"]) == set(tid.values())
    assert "[Customer ID]" in join["expressionOrCode"]


def test_worksheet_depends_on_its_filters_and_filters_on_columns():
    items = _items()
    ws = next(i for i in items if i["name"] == "S1" and i["type"] == "visual")
    fids = {i["id"] for i in _by(items, "filter")}
    assert fids <= set(ws["upstreamDependencies"])
    assert all(i["downstreamCount"] == 1 for i in _by(items, "filter"))


def test_connection_is_flagged_live():
    c = _by(_items(), "data_connection")[0]
    assert c["notes"].startswith("Live") and "db01" in c["notes"] and "sales" in c["notes"]


def test_each_kind_gets_a_tableau_rule_with_the_right_tier():
    eng = RuleEngine(build_default_rule_catalog())
    out = {}
    for i in _items():
        it = InventoryItem(id=i["id"], name=i["name"], type=i["type"], subType=i.get("subType"),
                           sourceContainer=i.get("sourceContainer") or "", dataType=None,
                           expressionOrCode=i.get("expressionOrCode"), complexityScore=i.get("complexityScore", 1),
                           upstreamCount=i["upstreamCount"], downstreamCount=i["downstreamCount"],
                           upstreamDependencies=[], downstreamDependencies=[], notes=i.get("notes"))
        rule, p = eng.classify(it)
        assert p.rule_id.startswith("tableau-"), (i["name"], p.rule_id)
        out[i["subType"]] = (p.rule_id, p.tier)
    assert out["Tableau Filter (categorical)"][1] == "GREEN" and out["Tableau Filter (range)"][1] == "GREEN"
    assert out["Tableau Filter (context)"][1] == "AMBER" and out["Tableau Filter (top N)"][1] == "AMBER"
    assert out["Tableau Join (left)"] == ("tableau-join-to-relationship-v1", "AMBER")
    assert out["Tableau Connection (sqlserver)"] == ("tableau-connection-to-source-v1", "AMBER")
    assert out["Tableau Group"][1] == out["Tableau Bin"][1] == out["Tableau Set"][1] == "AMBER"
    assert out["Tableau Action (filter)"][1] == "AMBER"
    assert out["Tableau Column (real)"] == ("tableau-column-to-model-column-v1", "GREEN")
    # nothing says "Spotfire" for a Tableau object
    for i in _items():
        it = InventoryItem(id=i["id"], name=i["name"], type=i["type"], subType=i.get("subType"),
                           sourceContainer="", dataType=None, expressionOrCode=i.get("expressionOrCode"),
                           complexityScore=1, upstreamCount=0, downstreamCount=0, upstreamDependencies=[],
                           downstreamDependencies=[], notes=i.get("notes"))
        _, p = eng.classify(it)
        assert "Spotfire" not in p.reason + p.power_bi_equivalent, (i["name"], p.reason)


def test_upload_warnings_say_whether_the_rows_can_be_read():
    import io
    import zipfile
    from app.services.tableau_service import tableau_data_warnings

    def pkg(*members):
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:
            z.writestr("w.twb", TWB)
            for m in members:
                z.writestr(m, "x")
        return b.getvalue()

    assert "no embedded data" in tableau_data_warnings(TWB, "w.twb")[0]
    assert tableau_data_warnings(pkg("Data/orders.csv"), "w.twbx") == []
    assert "live connection" in tableau_data_warnings(pkg(), "w.twbx")[0]
    w = tableau_data_warnings(pkg("Data/Extract.hyper"), "w.twbx")
    assert w and "Hyper" in w[0]
    assert "not a valid zip" in tableau_data_warnings(b"nope", "w.twbx")[0]


def test_saved_journeys_of_another_workbook_do_not_fail_the_build():
    """Seen in the field: a Spotfire journey saved for the application ('Temperature gravity under ground') was applied to
    a Tableau workbook whose only table is 'orders' and the whole Build failed."""
    import pandas as pd
    from app.desktop import journey_def as JD
    defs = [{"name": "Temperature: Spotfire filters", "table": "Temperature gravity under ground", "steps": []},
            {"name": "Orders journey", "table": "orders", "steps": []}]
    tables = {"orders": pd.DataFrame({"Region": ["East"]})}
    kept, dropped = JD.usable_for_source(defs, tables)
    assert [d["name"] for d in kept] == ["Orders journey"]
    assert [d["name"] for d in dropped] == ["Temperature: Spotfire filters"]
    assert JD.usable_for_source([], tables) == ([], []) and JD.usable_for_source(None, tables) == ([], [])
    kept, dropped = JD.usable_for_source(defs[:1], tables)         # nothing fits -> empty, so the plan proposes its own
    assert kept == [] and len(dropped) == 1
