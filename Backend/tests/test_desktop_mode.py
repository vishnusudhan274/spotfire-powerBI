"""Approach A (Power BI Desktop) offline checks: plan, PBIP/TMDL, agent core, comparison, journeys.

No Power BI Desktop, database or network is used. A FakeEngine stands in for the
local Analysis Services engine and answers each DAX text from the source data
(optionally perturbed) - it proves the plumbing, not that Desktop evaluates DAX.

Run:  pytest tests/test_desktop_mode.py      (or: python tests/test_desktop_mode.py)
"""
import base64
import importlib.util
import io
import json
import re
import sys
import tempfile
import zipfile
import zlib
from pathlib import Path
from types import SimpleNamespace

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.desktop import results as R  # noqa: E402
from app.desktop.pbip import build_package, q  # noqa: E402
from app.desktop.plan import build_plan, dax_str, source_step_values  # noqa: E402
from app.powerbi.config import Settings  # noqa: E402
from app.powerbi.source_data import SourceData  # noqa: E402
from app.powerbi.translator import build_column_index  # noqa: E402

S = Settings("t", "c", None, "w", "a", "p", "f", None, "0.01", "0", None, None, None, 1000, 25, 2, 1, 1, 1)
DF = pd.DataFrame({
    "Product": ["A", "A", "B", "B", "A", "C"],
    "Region": ["EMEA", "APAC", "EMEA", "EMEA", "EMEA", "APAC"],
    "Revenue": [10.5, 20.0, 5.0, 7.5, 4.0, 1.0],
    "Discount": [1.0, 2.0, 0.5, 0.5, 0.25, 0.0]})
ITEMS = [
    SimpleNamespace(id="t1", name="Sales", type="table", expressionOrCode=None),
    SimpleNamespace(id="c1", name="Net Revenue", type="calculation",
                    expressionOrCode="Sum([Revenue]) - Sum([Discount])"),
    SimpleNamespace(id="c2", name="Orders", type="calculation", expressionOrCode="Count([Revenue])"),
    SimpleNamespace(id="c3", name="Running", type="calculation",
                    expressionOrCode="Sum([Revenue]) OVER (AllPrevious([Product]))"),
]
SRC = SourceData(tables={"Sales": DF}, provenance={"Sales": "test"})
IDX = build_column_index(SRC.tables)


def plan_and_measures():
    return build_plan(S, ITEMS, SRC)


# ---------------------------------------------------------------- plan
def test_plan_translates_and_blocks_honestly():
    plan, measures = plan_and_measures()
    assert [m.name for m in measures] == ["Net Revenue", "Orders"]
    assert [b["itemName"] for b in plan["blocked"]] == ["Running"]      # unsupported -> BLOCKED, not guessed
    kinds = [x["kind"] for x in plan["queries"]]
    assert kinds.count("table_rows") == 1 and kinds.count("measure_total") == 2
    assert any(x["kind"] == "measure_slice" and x["slice_col"] == "Product" for x in plan["queries"])


def test_journey_plan_is_filter_then_clear_with_real_values():
    plan, _ = plan_and_measures()
    (j,) = plan["journeys"]
    assert [s["requested_action"] for s in j["steps"]] == [
        "Open the report (no filters)", "Filter Region = EMEA", "Also filter Product = A", "Clear all filters"]
    s2 = j["steps"][1]
    assert s2["dax"].startswith('EVALUATE ROW("Net Revenue", CALCULATE([Net Revenue], \'Sales\'[Region] = "EMEA")')
    vals = source_step_values(j, s2, SRC.tables, IDX)
    emea = DF[DF.Region == "EMEA"]
    assert float(vals["m00"]) == float(emea.Revenue.sum() - emea.Discount.sum())
    assert vals["m01"] == "4"
    assert dax_str('a"b') == '"a""b"'


# ---------------------------------------------------------------- PBIP / TMDL
def _package(visuals=True):
    plan, measures = plan_and_measures()
    files = build_package(S, run_id="run-1", name="AssureBI-test", tables=SRC.tables, measures=measures,
                          plan=plan, token="tok123", server_url="http://127.0.0.1:8000",
                          tenant_id="tenant-default", visuals=visuals)
    return plan, files


def test_package_layout_and_tmdl():
    _, f = _package()
    must = ["AssureBI-test.pbip", "AssureBI-test.SemanticModel/definition.pbism",
            "AssureBI-test.SemanticModel/definition/model.tmdl",
            "AssureBI-test.SemanticModel/definition/database.tmdl",
            "AssureBI-test.SemanticModel/definition/tables/Sales.tmdl",
            "AssureBI-test.Report/definition.pbir", "AssureBI-test.Report/definition/report.json",
            "assurebi/config.json", "assurebi/validation_queries.json", "assurebi/journeys.json",
            "assurebi/assurebi_agent.py", "assurebi/run_agent.bat", "README_FIRST.txt"]
    for m in must:
        assert m in f, m
    pbip = json.loads(f["AssureBI-test.pbip"])
    assert pbip["artifacts"][0]["report"]["path"] == "AssureBI-test.Report"
    assert json.loads(f["AssureBI-test.Report/definition.pbir"])["datasetReference"]["byPath"]["path"] \
        == "../AssureBI-test.SemanticModel"
    assert "ref table 'Sales'" in f["AssureBI-test.SemanticModel/definition/model.tmdl"]
    t = f["AssureBI-test.SemanticModel/definition/tables/Sales.tmdl"]
    assert t.startswith("table 'Sales'")
    assert "\tmeasure 'Net Revenue' = SUM('Sales'[Revenue]) - SUM('Sales'[Discount])" in t
    assert "\tcolumn 'Revenue'\n\t\tdataType: double" in t
    assert "\tpartition 'Sales' = m\n\t\tmode: import\n\t\tsource =\n" in t
    assert "\r\n" in f["assurebi/run_agent.bat"]
    cfg = json.loads(f["assurebi/config.json"])
    assert cfg["agent_token"] == "tok123" and cfg["upload_path"] == "/v1/desktop/runs/run-1/results"
    # TMDL indentation uses tabs only
    assert not re.search(r"^ +\S", t, re.M) or all(l.startswith("\t") for l in t.splitlines() if l.strip())


def test_tmdl_embedded_data_round_trips():
    _, f = _package()
    t = f["AssureBI-test.SemanticModel/definition/tables/Sales.tmdl"]
    lines = [l.strip() for l in t.splitlines()]
    i = lines.index("Packed =")
    parts = []
    for l in lines[i + 1:]:
        if l.startswith("Rows ="):
            break
        parts.append(l.rstrip("&,").strip().strip('"'))
    rows = json.loads(zlib.decompress(base64.b64decode("".join(parts)), -15))
    assert len(rows) == 6 and rows[0][:2] == ["A", "EMEA"] and rows[0][2] == 10.5


def test_quote_escaping_and_no_visuals_option():
    assert q("O'Brien [x]") == "'O''Brien [x]'"
    _, f = _package(visuals=False)
    assert not any("/visuals/card" in p for p in f)


def test_agent_file_is_valid_python_and_embedded_verbatim():
    _, f = _package()
    compile(f["assurebi/assurebi_agent.py"], "assurebi_agent.py", "exec")
    queries = json.loads(f["assurebi/validation_queries.json"])["queries"]
    assert queries[0]["dax"].startswith("EVALUATE ROW(")


# ---------------------------------------------------------------- agent core
def load_agent():
    spec = importlib.util.spec_from_file_location("assurebi_agent", ROOT / "app/desktop/agent_src/assurebi_agent.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class FakeEngine:
    """Answers each DAX text from the source data; `bump` perturbs one query's result."""

    def __init__(self, plan, bump=None, fail=None, bare_names=False):
        self.map, self.bump, self.fail, self.bare = {}, bump or {}, fail or set(), bare_names
        by_item = {m["itemId"]: m for m in plan["measures"]}
        for qq in plan["queries"]:
            self.map[qq["dax"]] = (qq["name"], R._source_rows(qq, by_item, SRC.tables, IDX))
        for j in plan["journeys"]:
            for st in j["steps"]:
                vals = source_step_values(j, st, SRC.tables, IDX)
                row = {f"[{m['measure']}]": vals[m["metric_id"]] for m in st["measures"]}
                self.map[st["dax"]] = (f"{j['id']}#{st['step_number']}", [row])

    def query(self, dax):
        name, rows = self.map[dax]
        if name in self.fail:
            raise RuntimeError("The query failed in the engine")
        out = []
        for r in rows:
            o = {}
            for k, v in r.items():
                if k.startswith("["):  # measure/value columns are numeric; slice keys stay text
                    v = None if v is None else float(v)
                    if v is not None and name in self.bump:
                        v += self.bump[name]
                if self.bare and k.startswith("["):
                    k = k[1:-1]
                o[k] = v
            out.append(o)
        return out


def run_agent_core(plan, **kw):
    agent = load_agent()
    queries = [{"name": x["name"], "kind": x["kind"], "dax": x["dax"], "table": x["table"],
                "measure": x.get("measure")} for x in plan["queries"]]
    journeys = [{"id": j["id"], "name": j["name"], "steps": [
        {"step_number": s["step_number"], "requested_action": s["requested_action"], "dax": s["dax"],
         "measures": [m["measure"] for m in s["measures"]]} for s in j["steps"]]} for j in plan["journeys"]]
    eng = FakeEngine(plan, **kw)
    assert agent.data_loaded(eng, queries)
    body = agent.run_all(eng, queries, journeys)
    return agent.build_payload({"run_id": "run-1", "model_name": "AssureBI-test"}, body, port=1234,
                               refresh={"status": "Completed", "by": "user"}, engine_name="fake")


def test_port_discovery_reads_utf16_port_file(monkeypatch=None):
    agent = load_agent()
    with tempfile.TemporaryDirectory() as d:
        ws = Path(d) / "Microsoft" / "Power BI Desktop" / "AnalysisServicesWorkspaces" / "AnalysisServicesWorkspace_x" / "Data"
        ws.mkdir(parents=True)
        (ws / "msmdsrv.port.txt").write_bytes("54321".encode("utf-16"))
        import os
        old = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = d
        try:
            assert [p for _, p, _ in agent.find_ports()] == [54321]
        finally:
            if old is None:
                del os.environ["LOCALAPPDATA"]
            else:
                os.environ["LOCALAPPDATA"] = old


def test_agent_normalises_bare_measure_columns():
    plan, _ = plan_and_measures()
    payload = run_agent_core(plan, bare_names=True)
    tot = next(x for x in payload["queries"] if x["name"] == "total:c1")
    assert list(tot["rows"][0]) == ["[Net Revenue]"]


# ---------------------------------------------------------------- comparison
def _compare(payload, plan, oracle=None, ometa=None):
    return R.compare_metrics(S, plan, SRC.tables, IDX, payload, oracle, ometa or {})


def _oracle_from_source(plan):
    by_item = {m["itemId"]: m for m in plan["measures"]}
    o = {x["name"]: R._source_rows(x, by_item, SRC.tables, IDX) for x in plan["queries"]}
    return o, {"approval_ref": "APPROVED-1", "version": 1}


def test_matching_values_without_oracle_are_never_pass():
    plan, _ = plan_and_measures()
    recs = _compare(run_agent_core(plan), plan)
    statuses = {r["status"] for r in recs if r["cls"] != "TARGET_LOGIC_MISSING"}
    assert "PASS" not in statuses and "FAIL" not in statuses
    assert any(r["status"] == "BLOCKED" and r["cls"] == "TARGET_LOGIC_MISSING" for r in recs)


def test_three_way_pass_and_real_mismatch_fails():
    plan, _ = plan_and_measures()
    oracle, ometa = _oracle_from_source(plan)
    ok = _compare(run_agent_core(plan), plan, oracle, ometa)
    measured = [r for r in ok if r["cls"] != "TARGET_LOGIC_MISSING"]
    assert measured and all(r["status"] == "PASS" for r in measured), [(r["name"], r["status"], r["reason"]) for r in measured]
    bad = _compare(run_agent_core(plan, bump={"total:c1": 5.0}), plan, oracle, ometa)
    fails = [r for r in bad if r["status"] == "FAIL"]
    assert fails and all("Net Revenue" in r["name"] for r in fails)


def test_failed_or_missing_query_is_blocked_not_passed():
    plan, _ = plan_and_measures()
    payload = run_agent_core(plan, fail={"total:c2"})
    payload["queries"] = [x for x in payload["queries"] if x["name"] != "rows:t1"]
    recs = {r["name"] + "|" + r["context"]: r for r in _compare(payload, plan)}
    assert recs["Orders parity|Total (all rows)"]["status"] == "BLOCKED"
    assert "failed in the engine" in recs["Orders parity|Total (all rows)"]["reason"]
    assert recs["Sales parity|Row count"]["reason"].startswith("The Desktop agent did not return")


def test_validate_payload_rejects_wrong_run_and_schema():
    plan, _ = plan_and_measures()
    p = run_agent_core(plan)
    R.validate_payload(p, "run-1")
    for bad, run in ((dict(p, run_id="other"), "run-1"), (dict(p, schema="x"), "run-1"), ([], "run-1")):
        try:
            R.validate_payload(bad, run)
        except R.ResultsError:
            continue
        raise AssertionError("expected ResultsError")


# ---------------------------------------------------------------- journeys
def _replay(payload, plan, oracle=None, ometa=None):
    return R.replay_journeys(S, "run-1", plan, SRC.tables, IDX, payload, oracle, ometa or {})


def test_journey_replay_pass_fail_and_cascade():
    plan, _ = plan_and_measures()
    oracle, ometa = _oracle_from_source(plan)
    good = _replay(run_agent_core(plan), plan, oracle, ometa)
    assert [s["step_number"] for s in good["steps"]] == [1, 2, 3, 4]
    # approved oracle exists only for the unfiltered step; filtered steps stay INCONCLUSIVE (parity), never PASS
    assert [s["status"] for s in good["steps"]] == ["PASS", "INCONCLUSIVE", "INCONCLUSIVE", "PASS"]
    assert good["verdict"]["status"] in ("INCONCLUSIVE",)

    bad = _replay(run_agent_core(plan, bump={"journey-Sales#2": 3.0}), plan, oracle, ometa)
    assert [s["status"] for s in bad["steps"]] == ["PASS", "FAIL", "BLOCKED", "BLOCKED"]
    assert bad["verdict"]["status"] == "FAIL"


def test_journey_step_error_blocks_and_missing_results_block():
    plan, _ = plan_and_measures()
    res = _replay(run_agent_core(plan, fail={"journey-Sales#2"}), plan)
    assert res["steps"][1]["status"] == "BLOCKED" and "engine" in res["steps"][1]["behavior"]["reason"]
    empty = {"queries": [], "journeys": []}
    res = _replay(empty, plan)
    assert all(s["status"] == "BLOCKED" for s in res["steps"])


def test_runner_shim_publishes_result_where_engine_looks(tmp=None):
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        (d / "r.json").write_text(json.dumps({"ok": 1}))
        (d / "c.json").write_text(json.dumps({"desktop_result_file": str(d / "r.json")}))
        (d / "e.json").write_text(json.dumps({"run_id": "run-1", "steps": []}))
        import subprocess
        out = d / "out"
        p = subprocess.run([sys.executable, str(ROOT / "journey_runner/desktop_journey_runner.py"), "run",
                            "--config", str(d / "c.json"), "--expected", str(d / "e.json"),
                            "--output-dir", str(out), "--timeout-ms", "1"], capture_output=True, text=True)
        assert p.returncode == 0, p.stderr
        found = list(out.rglob("journey_result.json"))
        assert len(found) == 1 and json.loads(found[0].read_text()) == {"ok": 1}


def test_zip_roundtrip():
    from app.desktop.pbip import zip_files
    _, f = _package()
    z = zipfile.ZipFile(io.BytesIO(zip_files(f)))
    assert "AssureBI-test.pbip" in z.namelist() and z.testzip() is None


if __name__ == "__main__":
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("PASS", name)
            except Exception as exc:  # noqa: BLE001
                fails += 1
                import traceback
                print("FAIL", name, "->", repr(exc))
                traceback.print_exc()
    print("\n%s" % ("ALL PASSED" if not fails else f"{fails} FAILED"))
    sys.exit(1 if fails else 0)
