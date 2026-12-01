import io, zipfile
from pathlib import Path
from app.powerbi import source_data as sd


class _S:
    def __init__(self, tmp, data_dir=None):
        self.store_dir = tmp
        self.source_data_dir = data_dir


def _store(tmp, members):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n, b in members.items():
            z.writestr(n, b)
    sd.store_source_dxp(_S(tmp), buf.getvalue(), "t", "a", "s")


def test_dxp_without_embedded_data_says_data_is_linked(tmp_path):
    _store(tmp_path, {"AnalysisDocument.xml": "<x/>"})
    out = sd.load_source_tables(_S(tmp_path), "t", "a", "s", ["Sales", "Orders"])
    assert not out.tables
    msg = out.missing["Sales"]
    assert "no embedded data" in msg and "linked" in msg and "ASSUREBI_SOURCE_DATA_DIR" in msg
    assert out.missing["Sales"] == out.missing["Orders"]


def test_dxp_with_unmatched_parts_lists_them(tmp_path):
    _store(tmp_path, {"AnalysisDocument.xml": "<x/>", "Data/abc123.sbdf": b"\xdf\x5bxxxx", "Data/def456.sbdf": b"\xdf\x5byyyy"})
    out = sd.load_source_tables(_S(tmp_path), "t", "a", "s", ["Sales", "Orders"])
    assert "2 embedded data part(s)" in out.missing["Sales"] and "abc123.sbdf" in out.missing["Sales"]


def test_csv_in_data_dir_still_works(tmp_path):
    d = tmp_path / "data"; d.mkdir()
    (d / "Sales.csv").write_text("a,b\n1,2\n")
    out = sd.load_source_tables(_S(tmp_path, d), "t", "a", "s", ["Sales"])
    assert list(out.tables["Sales"].columns) == ["a", "b"]
