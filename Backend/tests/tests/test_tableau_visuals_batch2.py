"""Batch 2: Tableau worksheets -> Power BI visuals. Workbooks are generated here (one worksheet per case) so every mark
type, the dual axis, legends, calculated measures, filters and dashboard objects are exercised. Offline: the report parts
are parsed back and checked for shape; they have NOT been opened in Power BI Desktop.
Run: python -m pytest tests/test_tableau_visuals_batch2.py -q
"""
import json

import numpy as np
import pandas as pd

from app.powerbi.report_builder import build_report_files
from app.powerbi.tableau_visuals import conversion_report, tableau_visuals

DF = pd.DataFrame({
    "Region": ["East", "West", "South", "East", "West"], "Category": ["A", "B", "A", "B", "A"],
    "Segment": ["Consumer", "Corporate", "Consumer", "Consumer", "Corporate"],
    "Sales": [10.0, 20.0, 30.0, 40.0, 50.0], "Profit": [1.0, 2.0, 3.0, 4.0, 5.0],
    "Order Date": pd.to_datetime(["2024-01-01", "2024-02-01", "2024-03-01", "2024-04-01", "2024-05-01"]),
})
TABLES = {"orders": DF}
F = "[federated.x]"
MEASURES = [{"itemName": "Total Sales", "measure": "Total Sales", "table": "orders", "dax": "SUM('orders'[Sales])"}]


def sheet(name, mark="Bar", rows="", cols="", enc="", panes=None, flt=""):
    pane_xml = panes or f"<pane><mark class='{mark}' />{('<encodings>' + enc + '</encodings>') if enc else ''}</pane>"
    return (f"<worksheet name='{name}'><table><view>{flt}</view><panes>{pane_xml}</panes>"
            f"<rows>{rows}</rows><cols>{cols}</cols></table></worksheet>")


def wb(sheets, dashboards="", calcs=""):
    return (f"<?xml version='1.0'?><workbook><datasources><datasource name='federated.x'>{calcs}"
            f"</datasource></datasources><worksheets>{''.join(sheets)}</worksheets>"
            f"<dashboards>{dashboards}</dashboards></workbook>").encode()


def vis(sheets, **kw):
    return {v["title"]: v for v in tableau_visuals(wb(sheets, **{k: v for k, v in kw.items() if k in ("dashboards", "calcs")}),
                                                   "x.twb", TABLES, kw.get("measures"))}


def S(d, c, t="nk"):
    return f"{F}.[{d}:{c}:{t}]"


def test_column_and_bar_orientation_and_stacking():
    v = vis([sheet("col", rows=S("sum", "Sales", "qk"), cols=S("none", "Region")),
             sheet("bar", rows=S("none", "Region"), cols=S("sum", "Sales", "qk")),
             sheet("stack", rows=S("sum", "Sales", "qk"), cols=S("none", "Region"), enc=f"<color column='{S('none', 'Category')}' />")])
    assert v["col"]["target"] == "clusteredColumnChart" and v["bar"]["target"] == "clusteredBarChart"
    assert v["stack"]["target"] == "stackedColumnChart"
    assert v["stack"]["bindings"]["Series"] == [{"column": "Category", "agg": None}]
    assert v["stack"]["bindings"]["Category"] == [{"column": "Region", "agg": None}]      # the colour dim is not the axis


def test_line_area_and_date_automatic():
    v = vis([sheet("ln", "Line", S("sum", "Sales", "qk"), S("tmn", "Order Date", "qk")),
             sheet("ar", "Area", S("sum", "Sales", "qk"), S("tmn", "Order Date", "qk")),
             sheet("auto", "Automatic", S("sum", "Sales", "qk"), S("tmn", "Order Date", "qk"))])
    assert (v["ln"]["target"], v["ar"]["target"], v["auto"]["target"]) == ("lineChart", "areaChart", "lineChart")


def test_scatter_with_detail_and_size():
    v = vis([sheet("sc", "Circle", S("sum", "Profit", "qk"), S("sum", "Sales", "qk"),
                   enc=f"<size column='{S('avg', 'Sales', 'qk')}' /><color column='{S('none', 'Region')}' />",
                   )])["sc"]
    assert v["target"] == "scatterChart"
    assert v["bindings"]["X"] == [{"column": "Sales", "agg": 0}] and v["bindings"]["Y"] == [{"column": "Profit", "agg": 0}]
    assert v["bindings"]["Size"] == [{"column": "Sales", "agg": 1}]
    assert v["bindings"]["Details"] == [{"column": "Region", "agg": None}]


def test_dual_axis_bar_and_line_is_a_combo_chart():
    panes = (f"<pane><mark class='Automatic' /></pane>"
             f"<pane y-axis-name='{S('sum', 'Sales', 'qk')}'><mark class='Bar' /></pane>"
             f"<pane y-axis-name='{S('sum', 'Profit', 'qk')}'><mark class='Line' /></pane>")
    v = vis([sheet("dual", rows=f"({S('sum', 'Sales', 'qk')} + {S('sum', 'Profit', 'qk')})", cols=S("none", "Region"),
                   panes=panes)])["dual"]
    assert v["target"] == "lineClusteredColumnComboChart"
    assert v["bindings"]["Y"] == [{"column": "Sales", "agg": 0}] and v["bindings"]["Y2"] == [{"column": "Profit", "agg": 0}]


def test_crosstab_card_treemap_and_map():
    v = vis([sheet("xt", "Text", S("none", "Region"), S("none", "Category"), enc=f"<text column='{S('sum', 'Sales', 'qk')}' />"),
             sheet("kpi", "Text", "", "", enc=f"<text column='{S('sum', 'Sales', 'qk')}' />"),
             sheet("tm", "Square", "", "", enc=f"<size column='{S('sum', 'Sales', 'qk')}' /><color column='{S('none', 'Region')}' />"),
             sheet("mp", "Map", "", "", enc=f"<size column='{S('sum', 'Sales', 'qk')}' /><color column='{S('none', 'Region')}' />"
                   f"<lod column='{F}.[Latitude (generated)]' />")])
    assert v["xt"]["target"] == "pivotTable"
    assert [list(v["xt"]["bindings"]), v["xt"]["bindings"]["Values"]] == [["Rows", "Columns", "Values"], [{"column": "Sales", "agg": 0}]]
    assert v["kpi"]["target"] == "card" and v["kpi"]["bindings"] == {"Values": [{"column": "Sales", "agg": 0}]}
    assert v["tm"]["target"] == "treemap" and v["tm"]["bindings"]["Group"] == [{"column": "Region", "agg": None}]
    assert v["mp"]["target"] == "map" and v["mp"]["status"] == "PARTIAL"


def test_unconvertible_marks_are_reported_not_guessed():
    v = vis([sheet("g", "Gantt Bar", S("none", "Region"), S("sum", "Sales", "qk")),
             sheet("p", "Polygon", "", ""), sheet("none", "Bar", "", "")])
    assert all(x["status"] == "NOT_CONVERTED" for x in v.values())
    assert "Gantt" in " ".join(v["g"]["notes"])


def test_translated_calculated_field_is_bound_as_a_measure_and_untranslated_is_named():
    calcs = ("<column caption='Total Sales' datatype='real' name='[Calculation_1]' role='measure'>"
             "<calculation class='tableau' formula='SUM([Sales])'/></column>"
             "<column caption='Running' datatype='real' name='[Calculation_2]' role='measure'>"
             "<calculation class='tableau' formula='RUNNING_SUM(SUM([Sales]))'/></column>")
    v = vis([sheet("c", rows=f"({S('usr', 'Calculation_1', 'qk')} + {S('usr', 'Calculation_2', 'qk')})", cols=S("none", "Region"))],
            calcs=calcs, measures=MEASURES)["c"]
    assert v["bindings"]["Y"] == [{"measure": "Total Sales", "table": "orders"}]
    assert v["status"] == "PARTIAL" and "Running" in " ".join(v["notes"]) and "not translated" in " ".join(v["notes"])
    only_bad = vis([sheet("d", rows=S("usr", "Calculation_2", "qk"), cols=S("none", "Region"))], calcs=calcs, measures=MEASURES)["d"]
    assert only_bad["status"] == "NOT_CONVERTED"


def test_dashboard_objects_and_filters():
    dash = ("<dashboard name='Dash'><zones><zone id='1' type-v2='layout-basic' x='0' y='0' w='100000' h='100000'>"
            "<zone id='2' name='s1' x='0' y='0' w='50000' h='50000'/>"
            "<zone id='3' type-v2='text' x='50000' y='0' w='50000' h='10000'><formatted-text><run>Hello</run><run> world</run></formatted-text></zone>"
            f"<zone id='4' type-v2='filter' param='{S('none', 'Category')}' x='50000' y='10000' w='20000' h='20000'/>"
            "<zone id='5' type-v2='paramctrl' name='p' x='70000' y='10000' w='20000' h='20000'/>"
            "<zone id='6' type-v2='title' x='0' y='90000' w='100000' h='10000'/></zone></zones></dashboard>")
    flt = (f"<filter class='categorical' column='{S('none', 'Segment')}'><groupfilter function='member' member='&quot;Consumer&quot;'/></filter>"
           f"<filter class='quantitative' column='{S('sum', 'Sales', 'qk')}'><min>10</min><max>40.5</max></filter>")
    allv = tableau_visuals(wb([sheet("s1", rows=S("sum", "Sales", "qk"), cols=S("none", "Region"), flt=flt)], dashboards=dash),
                           "x.twb", TABLES)
    kinds = {v["spotfire_type"]: v for v in allv}
    assert kinds["Tableau text"]["text"] == "Hello world"
    assert kinds["Tableau quick filter"]["target"] == "slicer"
    assert kinds["Tableau parameter control"]["status"] == "NOT_CONVERTED"
    s1 = next(v for v in allv if v["title"] == "s1")
    assert s1["filters"] == [{"column": "Segment", "kind": "in", "values": ["Consumer"]},
                             {"column": "Sales", "kind": "range", "min": "10", "max": "40.5"}]
    assert all(v["page_title"] == "Dash" for v in allv)


def test_exclusion_filter_is_flagged_not_silently_dropped():
    flt = (f"<filter class='categorical' column='{S('none', 'Segment')}'>"
           "<groupfilter function='except'><groupfilter function='member' member='&quot;Consumer&quot;'/></groupfilter></filter>")
    v = vis([sheet("s", rows=S("sum", "Sales", "qk"), cols=S("none", "Region"), flt=flt)])["s"]
    assert v["status"] == "PARTIAL" and v["filters"] == [] and "exclusion" in " ".join(v["notes"])


def test_report_parts_are_valid_json_and_reference_real_fields():
    dash = ("<dashboard name='Dash'><zones><zone id='1' type-v2='layout-basic' x='0' y='0' w='100000' h='100000'>"
            "<zone id='2' name='c' x='0' y='0' w='50000' h='50000'/>"
            f"<zone id='4' type-v2='filter' param='{S('none', 'Category')}' x='50000' y='10000' w='20000' h='20000'/>"
            "<zone id='3' type-v2='text' x='50000' y='0' w='50000' h='10000'><formatted-text><run>Hi</run></formatted-text></zone>"
            "</zone></zones></dashboard>")
    calcs = ("<column caption='Total Sales' datatype='real' name='[Calculation_1]' role='measure'>"
             "<calculation class='tableau' formula='SUM([Sales])'/></column>")
    flt = f"<filter class='categorical' column='{S('none', 'Segment')}'><groupfilter function='member' member='&quot;Consumer&quot;'/></filter>"
    vs = tableau_visuals(wb([sheet("c", rows=S("usr", "Calculation_1", "qk"), cols=S("none", "Region"), flt=flt)],
                            dashboards=dash, calcs=calcs), "x.twb", TABLES, MEASURES)
    files = build_report_files("local", [], vs, "none")
    parsed = {k: json.loads(v) for k, v in files.items()}
    visuals = {k: v for k, v in parsed.items() if "/visuals/" in k}
    kinds = sorted(v["visual"]["visualType"] for v in visuals.values())
    assert kinds == ["clusteredColumnChart", "slicer", "textbox"]
    chart = next(v for v in visuals.values() if v["visual"]["visualType"] == "clusteredColumnChart")
    y = chart["visual"]["query"]["queryState"]["Y"]["projections"][0]
    assert y["field"] == {"Measure": {"Expression": {"SourceRef": {"Entity": "orders"}}, "Property": "Total Sales"}}
    cond = chart["filterConfig"]["filters"][0]["filter"]["Where"][0]["Condition"]["In"]
    assert cond["Values"] == [[{"Literal": {"Value": "'Consumer'"}}]]
    assert chart["filterConfig"]["filters"][0]["field"]["Column"]["Property"] == "Segment"
    slicer = next(v for v in visuals.values() if v["visual"]["visualType"] == "slicer")
    assert slicer["visual"]["query"]["queryState"]["Values"]["projections"][0]["field"]["Column"]["Property"] == "Category"
    assert "filterConfig" not in slicer


def test_conversion_report_lists_every_visual_with_its_status():
    v = tableau_visuals(wb([sheet("a", rows=S("sum", "Sales", "qk"), cols=S("none", "Region")),
                            sheet("g", "Gantt Bar", S("none", "Region"), S("sum", "Sales", "qk"))]), "x.twb", TABLES)
    r = conversion_report(v)
    assert "[CONVERTED] a" in r and "[NOT_CONVERTED] g" in r
