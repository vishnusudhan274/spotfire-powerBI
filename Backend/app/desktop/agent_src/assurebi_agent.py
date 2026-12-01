#!/usr/bin/env python3
"""AssureBI local agent - runs on the machine where Power BI Desktop has the model open.

What it does
  1. Finds the local Analysis Services port of the open Power BI Desktop file.
  2. Runs every DAX query in validation_queries.json and every journey step in journeys.json.
  3. Writes powerbi_results.json and uploads it to the AssureBI backend (unless --no-upload).

Modes
  normal  : you open the model and click Refresh yourself, then run the agent.
  --auto  : hands-free. Waits for the engine of a Desktop session started after --after,
            refreshes the model through the local engine, waits for the data, runs, uploads.
            run_assurebi.ps1 starts Desktop and calls this for you.

Needs (Windows, once):  pip install pythonnet   (run_assurebi.ps1 does it for you; the .exe needs nothing)
Power BI Desktop ships the ADOMD client DLL; the agent finds it automatically.
Nothing else is installed or changed; the agent only READS the model
(except --refresh, which sends a refresh command to the local engine).
"""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

AGENT_VERSION = "1.1"
# When bundled with PyInstaller the data files sit next to the .exe, not in the temp unpack folder.
HERE = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent

# ---------------------------------------------------------------- port discovery
def _workspace_roots() -> list[Path]:
    roots = []
    local = os.environ.get("LOCALAPPDATA")
    if local:
        roots.append(Path(local) / "Microsoft" / "Power BI Desktop" / "AnalysisServicesWorkspaces")
    home = os.environ.get("USERPROFILE")
    if home:
        roots.append(Path(home) / "Microsoft" / "Power BI Desktop Store App" / "AnalysisServicesWorkspaces")
    return roots


def _read_port_file(p: Path) -> int | None:
    raw = p.read_bytes()
    for enc in ("utf-16", "utf-8", "ascii"):
        try:
            txt = raw.decode(enc).strip().strip("\ufeff")
            if txt.isdigit():
                return int(txt)
        except UnicodeError:
            continue
    return None


def find_ports(after: float = 0.0) -> list[tuple[float, int, Path]]:
    """All local Desktop engines, newest first: (mtime, port, file). `after` = ignore older sessions."""
    found = []
    for root in _workspace_roots():
        for f in glob.glob(str(root / "*" / "Data" / "msmdsrv.port.txt")):
            p = Path(f)
            port = _read_port_file(p)
            if port and p.stat().st_mtime >= after:
                found.append((p.stat().st_mtime, port, p))
    return sorted(found, reverse=True)


# ---------------------------------------------------------------- ADOMD engine
ADOMD_DLL_NAMES = ("Microsoft.AnalysisServices.AdomdClient.dll",   # standalone ADOMD.NET
                   "Microsoft.PowerBI.AdomdClient.dll")             # ships with Power BI Desktop (bin folder)


def _find_adomd() -> str | None:
    """Full path of an ADOMD client DLL, or None. Checks ADOMD_DLL_DIR, the running Desktop, then usual folders."""
    cands = []
    env = os.environ.get("ADOMD_DLL_DIR")
    if env:
        cands.append(env)
    pf = [os.environ.get("ProgramFiles", r"C:\Program Files"),
          os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")]
    local = os.environ.get("LOCALAPPDATA")
    for base in pf + ([os.path.join(local, "Programs")] if local else []):
        cands += glob.glob(os.path.join(base, "Microsoft Power BI Desktop", "bin"))
        cands += glob.glob(os.path.join(base, "Power BI Desktop", "bin"))
        cands += glob.glob(os.path.join(base, "Microsoft.NET", "ADOMD.NET", "*"))
        cands += glob.glob(os.path.join(base, "Microsoft SQL Server", "*", "SDK", "Assemblies"))
    cands += glob.glob(os.path.join(pf[0], "WindowsApps", "Microsoft.MicrosoftPowerBIDesktop_*", "bin"))
    for c in cands:
        for name in ADOMD_DLL_NAMES:
            f = os.path.join(c, name) if c else ""
            if f and os.path.exists(f):
                return f
    return None


class EngineNotReady(Exception):
    """The engine port exists but the engine does not accept connections (yet). Retry later."""


class AdomdEngine:
    """Runs DAX / TMSL against the local Desktop engine through ADOMD.NET (pythonnet)."""

    def __init__(self, port: int):
        try:
            import clr  # type: ignore  # pythonnet
        except ImportError as exc:
            raise SystemExit("pythonnet is missing. Run:  pip install pythonnet") from exc
        dll = _find_adomd()
        if not dll:
            raise SystemExit(
                "Could not find an ADOMD client DLL. Looked for "
                + " / ".join(ADOMD_DLL_NAMES)
                + " in Power BI Desktop's bin folder and the usual install folders.\n"
                "Set ADOMD_DLL_DIR to the folder that contains one of them, e.g.\n"
                '  $env:ADOMD_DLL_DIR = "C:\\Program Files\\Microsoft Power BI Desktop\\bin"')
        folder = os.path.dirname(dll)
        sys.path.append(folder)
        os.environ["PATH"] = folder + os.pathsep + os.environ.get("PATH", "")
        try:
            clr.AddReference(dll)  # full path: works for either DLL name
        except Exception as exc:  # noqa: BLE001
            raise SystemExit(f"Found {dll} but could not load it.\n{exc}") from exc
        cmd_cls = conn_cls = None
        for ns in ("Microsoft.AnalysisServices.AdomdClient", "Microsoft.PowerBI.AdomdClient"):
            try:
                mod = __import__(ns, fromlist=["AdomdCommand", "AdomdConnection"])
                cmd_cls, conn_cls = mod.AdomdCommand, mod.AdomdConnection
                break
            except Exception:  # noqa: BLE001
                continue
        if conn_cls is None:
            raise SystemExit(f"Loaded {dll} but could not find AdomdConnection in it.")
        self._cmd_cls = cmd_cls
        self.port = port
        last = None
        for cs in (f"Data Source=localhost:{port}", f"Provider=MSOLAP;Data Source=localhost:{port}"):
            try:
                self.conn = conn_cls(cs)
                self.conn.Open()
                last = None
                break
            except Exception as exc:  # noqa: BLE001
                last = exc
        if last is not None:
            raise EngineNotReady(f"Connected to the DLL but not to localhost:{port}: {last}")

    @staticmethod
    def _py(v):
        if v is None:
            return None
        t = type(v).__name__
        if t == "DBNull":
            return None
        if isinstance(v, (int, float, bool, str)):
            return v
        return str(v)

    def catalogs(self) -> list[str]:
        rows = self.query("SELECT [CATALOG_NAME] FROM $SYSTEM.DBSCHEMA_CATALOGS")
        return [str(next(iter(r.values()))) for r in rows]

    def query(self, text: str) -> list[dict]:
        cmd = self._cmd_cls(text, self.conn)
        rd = cmd.ExecuteReader()
        try:
            names = [rd.GetName(i) for i in range(rd.FieldCount)]
            out = []
            while rd.Read():
                out.append({n: self._py(rd.GetValue(i)) for i, n in enumerate(names)})
            return out
        finally:
            rd.Close()

    def refresh(self) -> None:
        cats = self.catalogs()
        if not cats:
            raise RuntimeError("No database found in the local engine.")
        tmsl = json.dumps({"refresh": {"type": "full", "objects": [{"database": cats[0]}]}})
        self._cmd_cls(tmsl, self.conn).ExecuteNonQuery()

    def close(self) -> None:
        try:
            self.conn.Close()
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------- core (engine-agnostic)
def _norm_cols(rows: list[dict], measure_names: list[str]) -> list[dict]:
    """Measure columns must look like '[Name]'; some providers return bare 'Name'."""
    out = []
    for r in rows:
        n = {}
        for k, v in r.items():
            if k in measure_names or k == "Rows":
                k = f"[{k}]"
            n[k] = v
        out.append(n)
    return out


def run_all(engine, queries: list[dict], journeys: list[dict]) -> dict:
    qres = []
    for q in queries:
        t0 = time.perf_counter()
        rec = {"name": q["name"], "dax": q["dax"], "status": "OK", "rows": [], "error": None}
        try:
            names = [q["measure"]] if q.get("measure") else []
            rec["rows"] = _norm_cols(engine.query(q["dax"]), names)
        except Exception as exc:  # noqa: BLE001
            rec["status"], rec["error"] = "ERROR", f"{type(exc).__name__}: {exc}"[:1500]
        rec["duration_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        qres.append(rec)
    jres = []
    for j in journeys:
        steps = []
        for s in j["steps"]:
            t0 = time.perf_counter()
            rec = {"step_number": s["step_number"], "requested_action": s["requested_action"],
                   "dax": s["dax"], "status": "OK", "rows": [], "error": None}
            try:
                rec["rows"] = _norm_cols(engine.query(s["dax"]), s.get("measures", []))
            except Exception as exc:  # noqa: BLE001
                rec["status"], rec["error"] = "ERROR", f"{type(exc).__name__}: {exc}"[:1500]
            rec["duration_ms"] = round((time.perf_counter() - t0) * 1000, 1)
            steps.append(rec)
        jres.append({"journey_id": j["id"], "name": j["name"], "steps": steps})
    return {"queries": qres, "journeys": jres}


def data_loaded(engine, queries: list[dict]) -> bool:
    probe = [q for q in queries if q["kind"] == "table_rows"]
    for q in probe:
        try:
            rows = engine.query(q["dax"])
            v = next(iter(rows[0].values())) if rows else 0
            if v and float(v) > 0:
                return True
        except Exception:  # noqa: BLE001
            return False
    return False


def check_rows(engine, queries: list[dict]) -> dict:
    """Compare every table's row count in the engine with what the package embedded.

    This is the proof that a refresh really loaded the data: an unrefreshed table has no rows,
    a half-loaded one has the wrong count.  Returns {"ok": bool, "tables": {name: {actual, expected}}}.
    """
    tables, ok = {}, True
    for q in queries:
        if q["kind"] != "table_rows":
            continue
        try:
            rows = engine.query(q["dax"])
            v = next(iter(rows[0].values())) if rows else None
            actual = int(float(v)) if v not in (None, "") else 0
        except Exception:  # noqa: BLE001
            actual = -1
        exp = q.get("expected_rows")
        good = actual > 0 if exp is None else actual == int(exp)
        ok = ok and good
        tables[q["table"]] = {"actual": actual, "expected": exp, "ok": good}
    return {"ok": ok and bool(tables), "tables": tables}


def describe_rows(chk: dict) -> str:
    bad = [f"{t}: {v['actual']} rows, expected {v['expected']}" for t, v in chk["tables"].items() if not v["ok"]]
    return "; ".join(bad) if bad else "all tables match"


def partition_states(engine) -> list[dict]:
    """Evidence from the engine itself (partition state + last refreshed time). Best effort."""
    try:
        return [{k: (None if v is None else str(v)) for k, v in r.items()}
                for r in engine.query("SELECT [Name], [State], [RefreshedTime] FROM $SYSTEM.TMSCHEMA_PARTITIONS")]
    except Exception:  # noqa: BLE001
        return []


def has_our_tables(engine, queries: list[dict]) -> bool:
    """True when this engine hosts the model from OUR package (not some other open Desktop file)."""
    want = {q["table"].lower() for q in queries if q["kind"] == "table_rows"}
    try:
        have = {str(next(iter(r.values()))).lower()
                for r in engine.query("SELECT [Name] FROM $SYSTEM.TMSCHEMA_TABLES")}
    except Exception:  # noqa: BLE001
        return True   # cannot tell; do not block
    return not want or want <= have


def build_payload(cfg: dict, body: dict, *, port, refresh: dict, engine_name: str) -> dict:
    return {"schema": "assurebi.desktop.results/1", "run_id": cfg["run_id"],
            "model_name": cfg["model_name"], "captured_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "agent_version": AGENT_VERSION, "engine": engine_name, "port": port,
            "refresh": refresh, **body}


def upload(cfg: dict, payload: dict, server: str | None) -> dict:
    url = (server or cfg["server_url"]).rstrip("/") + cfg["upload_path"]
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), method="POST", headers={
        "Content-Type": "application/json", "X-Agent-Token": cfg["agent_token"],
        "X-Tenant-Id": cfg.get("tenant_id", "tenant-default")})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        raise SystemExit(f"Upload failed: HTTP {e.code} {e.read().decode('utf-8', 'replace')[:500]}") from e
    except urllib.error.URLError as e:
        raise SystemExit(f"Upload failed: cannot reach {url} ({e.reason}). Results are saved in the "
                         f"output file; use --server or upload that file in the AssureBI UI.") from e


# ---------------------------------------------------------------- auto mode
def connect_when_ready(port_arg: int | None, after: float, timeout: int, queries: list[dict]):
    """Wait until a Desktop engine hosting OUR model accepts connections and has it loaded."""
    deadline = time.time() + timeout
    announced = set()
    last = "no Power BI Desktop engine found yet"
    while time.time() < deadline:
        ports = [(0.0, port_arg, None)] if port_arg else find_ports(after)
        for _, port, _f in ports:
            if port not in announced:
                print(f"Found Power BI Desktop engine on localhost:{port}; checking it ...")
                announced.add(port)
            try:
                eng = AdomdEngine(port)
            except EngineNotReady as exc:
                last = str(exc)
                continue
            if eng.catalogs() and has_our_tables(eng, queries):
                print(f"Using the engine on localhost:{port} (it hosts this package's model).")
                return eng
            last = f"the engine on port {port} is not hosting this package's model (or it is still loading)"
            eng.close()
        time.sleep(3)
    raise SystemExit(f"Gave up after {timeout}s: {last}.\n"
                     "Check that Power BI Desktop opened the .pbip (preview features PBIP / TMDL / PBIR enabled, "
                     "any 'open this project' prompt accepted).")


def refresh_and_wait(engine, queries: list[dict], wait: int) -> dict:
    """TMSL full refresh through the local engine, then wait until every table has the expected rows."""
    before = check_rows(engine, queries)
    print("Before refresh:", describe_rows(before))
    try:
        engine.refresh()
        print("Refresh command accepted by the engine.")
    except Exception as exc:  # noqa: BLE001
        return {"status": "Failed", "by": "agent", "error": str(exc)[:1000], "rows_before": before["tables"]}
    deadline = time.time() + wait
    after = check_rows(engine, queries)
    while not after["ok"] and time.time() < deadline:
        time.sleep(3)
        after = check_rows(engine, queries)
    print("After refresh: ", describe_rows(after))
    rec = {"by": "agent", "verified": after["ok"], "rows_before": before["tables"], "rows_after": after["tables"],
           "partitions": partition_states(engine)}
    if after["ok"]:
        return {"status": "Completed", **rec}
    return {"status": "Failed", "error": f"Row counts do not match the package after {wait}s: {describe_rows(after)}", **rec}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="AssureBI Power BI Desktop agent")
    ap.add_argument("--port", type=int, help="Analysis Services port (default: auto-detect)")
    ap.add_argument("--config", default=str(HERE / "config.json"))
    ap.add_argument("--server", help="AssureBI backend URL (default: from config.json)")
    ap.add_argument("--out", default="powerbi_results.json")
    ap.add_argument("--no-upload", action="store_true")
    ap.add_argument("--refresh", action="store_true",
                    help="ask the local engine to refresh first (experimental; otherwise click Refresh in Desktop)")
    ap.add_argument("--list-ports", action="store_true")
    ap.add_argument("--auto", action="store_true",
                    help="hands-free: wait for the engine, refresh through it, run, upload (never asks questions)")
    ap.add_argument("--after", type=float, default=0.0,
                    help="only use a Desktop session started after this Unix time (avoids picking an old session)")
    ap.add_argument("--wait", type=int, default=300, help="--auto: seconds to wait for the engine (default 300)")
    ap.add_argument("--refresh-wait", type=int, default=180, help="--auto: seconds to wait for data after refresh")
    a = ap.parse_args(argv)

    if a.list_ports:
        for mt, port, p in find_ports():
            print(port, time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(mt)), p)
        return 0

    cfg = json.loads(Path(a.config).read_text(encoding="utf-8"))
    queries = json.loads((HERE / "validation_queries.json").read_text(encoding="utf-8"))["queries"]
    journeys = json.loads((HERE / "journeys.json").read_text(encoding="utf-8"))["journeys"]

    if a.auto:
        engine = connect_when_ready(a.port, a.after, a.wait, queries)
        port = engine.port
        refresh = {"status": "NotAttempted"}
        try:
            refresh = refresh_and_wait(engine, queries, a.refresh_wait)
            if refresh["status"] != "Completed":
                print("Automatic refresh did not work:", refresh.get("error"))
                print("Click Refresh in Power BI Desktop, then run the agent again without --auto.")
                return 3
            body = run_all(engine, queries, journeys)
        finally:
            engine.close()
    else:
        port = a.port
        if not port:
            ports = find_ports(a.after)
            if not ports:
                print("No open Power BI Desktop model found. Open the .pbip in Power BI Desktop first.")
                return 2
            if len(ports) > 1:
                print(f"Several Desktop sessions found; using the newest (port {ports[0][1]}). Use --port to choose.")
            port = ports[0][1]
        print(f"Connecting to localhost:{port} ...")
        try:
            engine = AdomdEngine(port)
        except EngineNotReady as exc:
            raise SystemExit(str(exc)) from exc
        refresh = {"status": "NotAttempted"}
        try:
            if a.refresh:
                try:
                    engine.refresh()
                    refresh = {"status": "Completed", "by": "agent"}
                except Exception as exc:  # noqa: BLE001
                    refresh = {"status": "Failed", "error": str(exc)[:1000]}
                    print("Refresh via agent failed; click Refresh in Power BI Desktop instead:", exc)
            chk = check_rows(engine, queries)
            while not chk["ok"]:
                msg = f"The model is not fully loaded ({describe_rows(chk)})."
                if not sys.stdin.isatty():
                    print(msg, "Click Refresh in Power BI Desktop, then run the agent again.")
                    return 3
                input(msg + " Click Refresh in Power BI Desktop, then press Enter...")
                chk = check_rows(engine, queries)
            if refresh["status"] == "NotAttempted":
                refresh = {"status": "Completed", "by": "user", "verified": True,
                           "rows_after": chk["tables"], "partitions": partition_states(engine)}
            body = run_all(engine, queries, journeys)
        finally:
            engine.close()
    payload = build_payload(cfg, body, port=port, refresh=refresh, engine_name="adomd")
    Path(a.out).write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    ok = sum(1 for q in body["queries"] if q["status"] == "OK")
    print(f"Ran {len(body['queries'])} queries ({ok} ok) and {sum(len(j['steps']) for j in body['journeys'])} journey steps. Saved {a.out}")
    if not a.no_upload:
        res = upload(cfg, payload, a.server)
        print("Uploaded:", res.get("summary") or res)
    return 0


if __name__ == "__main__":
    sys.exit(main())
