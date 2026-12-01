"""Offline checks: translation, source-side evaluation, model.bim, comparison."""
import base64, json, zlib
import pandas as pd
import pytest

from app.powerbi.config import Settings
from app.powerbi.model_builder import MeasureDef, build_model_bim
from app.powerbi.queries import measure_queries, table_query
from app.powerbi.translator import Unsupported, build_column_index, evaluate_source, translate
from app.powerbi.compare_runs import compare_query

S = Settings("t", "c", None, "w", "a", "p", "f", None, None, None, None, None, None, 1000, 25, 2, 1, 1, 1)
DF = pd.DataFrame({"Product": ["A", "A", "B"], "Revenue": [10.5, 20.0, 5.0],
                   "Discount": [1.0, 2.0, 0.5], "Id": [1, 2, 3]})
T = {"Sales": DF}
IDX = build_column_index(T)


def test_translate_and_evaluate():
    tr = translate("Sum([Revenue]) - Sum([Discount])", T, IDX)
    assert tr.dax == "SUM('Sales'[Revenue]) - SUM('Sales'[Discount])"
    assert evaluate_source("Sum([Revenue]) - Sum([Discount])", DF, "Sales", IDX) == pytest.approx(32.0)
    assert translate("DistinctCount([Product])", T, IDX).dax == "DISTINCTCOUNTNOBLANK('Sales'[Product])"


def test_unsupported_is_rejected_not_guessed():
    with pytest.raises(Unsupported):
        translate("Sum([Revenue]) OVER (AllPrevious([Product]))", T, IDX)
    with pytest.raises(Unsupported):
        translate("Sum([Missing])", T, IDX)


def test_model_bim_roundtrip():
    bim = build_model_bim(S, "m", T, [MeasureDef("Total Revenue", "Sales", "SUM('Sales'[Revenue])")])
    tbl = bim["model"]["tables"][0]
    assert tbl["measures"][0]["name"] == "Total Revenue"
    packed = "".join(l.strip().rstrip('&,').strip().strip('"') for l in tbl["partitions"][0]["source"]["expression"][2:-5])
    rows = json.loads(zlib.decompress(base64.b64decode(packed), -15))
    assert rows[0][1] == 10.5 and len(rows) == 3


def test_query_plan_and_compare_modes():
    qs = measure_queries(S, "calc1", "Total Revenue", "Sales", "Total Revenue", DF)
    assert qs[0].dax == 'EVALUATE ROW("Total Revenue", [Total Revenue])'
    assert any(q.kind == "measure_slice" and q.slice_col == "Product" for q in qs)
    assert table_query("t1", "Sales", "Sales").dax.endswith("COUNTROWS('Sales'))")
    src = [{"[Total Revenue]": "35.5"}]
    # parity only: a match is never PASS
    rows = compare_query({"name": "x", "tolerance": {"abs": "0.01", "rel_pct": "0"}}, src, [{"[Total Revenue]": 35.5}])
    assert rows[0]["verdict"] == "INCONCLUSIVE"
    # approved oracle + approved tolerance: three-way can PASS
    rows = compare_query({"name": "x", "tolerance": {"abs": "0.01", "rel_pct": "0"}}, src,
                         [{"[Total Revenue]": 35.5}], [{"[Total Revenue]": "35.5"}])
    assert rows[0]["verdict"] == "PASS"
    # a real mismatch fails
    rows = compare_query({"name": "x", "tolerance": {"abs": "0.01", "rel_pct": "0"}}, src, [{"[Total Revenue]": 99}])
    assert rows[0]["verdict"] == "FAIL"
