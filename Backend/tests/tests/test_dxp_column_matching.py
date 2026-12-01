import io, json, zipfile
import pandas as pd
from app.powerbi import source_data as sd
from app.powerbi.dxp_columns import dxp_table_columns


def _xml(tables):
    """tables: {name: [columns]} -> AnalysisDocument.xml with DataTable / DataColumn objects."""
    objs, oid = [], 100
    objs.append('<TypeObject Id="1" FullTypeName="Spotfire.Dxp.Data.DataTable"/>')
    objs.append('<TypeObject Id="2" FullTypeName="Spotfire.Dxp.Data.DataColumn"/>')
    for tname, cols in tables.items():
        tid = oid; oid += 1
        objs.append(f'<Object Id="{tid}"><Type><TypeRef Value="1"/></Type><Field Name="Name">{tname}</Field></Object>')
        for c in cols:
            objs.append(f'<Object Id="{oid}"><Type><TypeRef Value="2"/></Type><Field Name="Name">{c}</Field>'
                        f'<Field Name="DataTable"><Value Value="{tid}"/></Field></Object>')
            oid += 1
    return "<Root>" + "".join(objs) + "</Root>"


def _dxp(tmp, tables, parts):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("AnalysisDocument.xml", _xml(tables))
        for name, cols in parts.items():
            z.writestr(name, b"\xdf\x5b" + json.dumps(cols).encode())
    sd.store_source_dxp(_S(tmp), buf.getvalue(), "t", "a", "s")


class _S:
    def __init__(self, tmp):
        self.store_dir = tmp
        self.source_data_dir = None


def _fake_sbdf(monkeypatch):
    def read(data):
        cols = json.loads(data[2:].decode())
        return pd.DataFrame({c: [1, 2] for c in cols})
    monkeypatch.setattr(sd, "_read_sbdf_bytes", read)


def test_table_columns_are_read_from_the_xml():
    got = dxp_table_columns(_xml({"Sales": ["Region", "Amount"], "Rates": ["Pair", "Rate"]}).encode())
    assert got == {"Sales": ["Region", "Amount"], "Rates": ["Pair", "Rate"]}


def test_parts_with_guid_names_are_matched_by_columns(tmp_path, monkeypatch):
    _fake_sbdf(monkeypatch)
    _dxp(tmp_path, {"Sales": ["Region", "Amount", "Date"], "Rates": ["Pair", "Rate"]},
         {"Data/3f2a9c.sbdf": ["Pair", "Rate"], "Data/77be01.sbdf": ["Region", "Amount", "Date"]})
    out = sd.load_source_tables(_S(tmp_path), "t", "a", "s", ["Sales", "Rates"])
    assert not out.missing
    assert list(out.tables["Sales"].columns) == ["Region", "Amount", "Date"]
    assert list(out.tables["Rates"].columns) == ["Pair", "Rate"]
    assert "matched by columns" in out.provenance["Sales"]


def test_identical_column_sets_are_not_guessed(tmp_path, monkeypatch):
    _fake_sbdf(monkeypatch)
    _dxp(tmp_path, {"A": ["x", "y"], "B": ["x", "y"]}, {"Data/p1.sbdf": ["x", "y"], "Data/p2.sbdf": ["x", "y"]})
    out = sd.load_source_tables(_S(tmp_path), "t", "a", "s", ["A", "B"])
    assert not out.tables and set(out.missing) == {"A", "B"}


def test_name_matching_still_wins_when_the_part_name_has_the_table(tmp_path, monkeypatch):
    _fake_sbdf(monkeypatch)
    _dxp(tmp_path, {"Sales": ["Region"]}, {"Data/Sales.sbdf": ["Region"]})
    out = sd.load_source_tables(_S(tmp_path), "t", "a", "s", ["Sales"])
    assert out.provenance["Sales"].startswith("dxp:Data/Sales.sbdf") and "columns" not in out.provenance["Sales"]
