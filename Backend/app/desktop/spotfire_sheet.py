"""Spotfire side of the journey comparison: a generated script and the results file it writes.

Flow
  1. Build writes   spotfire_outbox/Spotfire_Journey_<run_id>.py
     An IronPython script for Spotfire Analyst. For every journey step it applies the cumulative filters
     and reads each calculation with Spotfire's own expression engine. No expected value is embedded.
  2. Running the script writes Spotfire_Results_<run_id>.json (and a log) to a results folder.
  3. The results file is uploaded in the UI, or dropped into the inbox folder (spotfire_inbox,
     ASSUREBI_SPOTFIRE_INBOX). It is matched to its run by the run_id inside the file, not by file name.
  4. The Replay stage reads it (load_values) and uses those numbers as the Spotfire value of the
     three-way comparison (Spotfire vs Power BI vs approved Journey Oracle).

Pure file handling: no database, no network.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import os
import re
import zipfile
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Optional

from app.comparator import to_decimal
from app.desktop import filters as FL
from app.desktop.journey_oracle import entry_key
from app.powerbi.config import BACKEND_ROOT

TEMPLATE = Path(__file__).with_name("spotfire_runner.tpl")


# ------------------------------------------------------------------ folders
def outbox_dir() -> Path:
    return Path(os.getenv("ASSUREBI_SPOTFIRE_OUTBOX") or str(BACKEND_ROOT / "spotfire_outbox"))


def inbox_dir() -> Path:
    return Path(os.getenv("ASSUREBI_SPOTFIRE_INBOX") or str(BACKEND_ROOT / "spotfire_inbox"))


def _safe(run_id: str) -> str:
    return "".join(c if c.isalnum() or c in "._-" else "_" for c in run_id)


def script_path(run_id: str) -> Path:
    return outbox_dir() / f"Spotfire_Journey_{_safe(run_id)}.py"


def results_path(run_id: str) -> Path:
    return inbox_dir() / f"Spotfire_Results_{_safe(run_id)}.json"


def require_results() -> bool:
    """True: with no results file every Spotfire value is missing (INCONCLUSIVE) instead of
    falling back to the value computed from the source rows."""
    flag = os.getenv("ASSUREBI_SPOTFIRE_REQUIRE_RESULTS") or os.getenv("ASSUREBI_SPOTFIRE_REQUIRE_EXCEL") or ""
    return flag.strip().lower() in ("1", "true", "yes")


# ----------------------------------------------------------------- generate
def filter_text(filters: list[dict]) -> str:
    return FL.describe_all(filters)


def plan_rows(plan: dict) -> list[dict]:
    """One row per journey step x metric, in plan order."""
    rows = []
    for j in plan.get("journeys", []):
        for s in j["steps"]:
            for m in s["measures"]:
                rows.append({"key": entry_key(j["id"], s["step_number"], m["metric_id"]),
                             "journey_id": j["id"], "journey": j["name"], "table": j.get("table") or "",
                             "step": s["step_number"], "action": s["requested_action"],
                             "filters": filter_text(s["filters"]), "filter_defs": s["filters"],
                             "measure": m["measure"], "expression": m.get("expression") or ""})
    return rows


def _py(o: Any) -> str:
    """Python literal that IronPython 2.7 reads back unchanged (ASCII only, unicode strings)."""
    if o is None or isinstance(o, bool):
        return repr(o)
    if isinstance(o, (int, float)):
        return repr(o)
    if isinstance(o, (list, tuple)):
        return "[" + ", ".join(_py(x) for x in o) + "]"
    if isinstance(o, dict):
        return "{" + ", ".join(f"{_py(str(k))}: {_py(v)}" for k, v in o.items()) + "}"
    return "u" + json.dumps(str(o), ensure_ascii=True)


def write_script(run_id: str, application_id: str, plan: dict) -> Path:
    rows = plan_rows(plan)
    steps = [{"key": r["key"], "journey_id": r["journey_id"], "journey": r["journey"], "table": r["table"],
              "step": r["step"], "filters": r["filter_defs"], "filters_text": r["filters"],
              "measure": r["measure"], "expression": r["expression"]} for r in rows]
    n_steps = len({(r["journey_id"], r["step"]) for r in rows})
    text = (TEMPLATE.read_text(encoding="utf-8")
            .replace("__RUN_ID__", _safe(run_id))
            .replace("__APP_ID__", str(application_id))
            .replace("__GENERATED__", dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"))
            .replace("__STEP_COUNT__", str(n_steps))
            .replace("__VALUE_COUNT__", str(len(rows)))
            .replace("__STEPS__", "[\n    " + ",\n    ".join(_py(s) for s in steps) + "\n]"))
    path = script_path(run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\r\n")
    return path


# ------------------------------------------------------------------ upload
MAX_ZIP_BYTES = 100_000_000
MAX_IMAGE_BYTES = 10_000_000
_SHOT = re.compile(r"^screens/([A-Za-z0-9._-]+\.png)$")


def screens_dir(run_id: str) -> Path:
    from app.desktop import store
    return store.run_dir(run_id) / "spotfire_screens"


def screen_path(run_id: str, name: str) -> Optional[Path]:
    if not re.fullmatch(r"[A-Za-z0-9._-]+\.png", name or ""):
        return None
    p = screens_dir(run_id) / name
    return p if p.is_file() else None


def unpack_upload(raw: bytes) -> tuple[bytes, dict[str, bytes]]:
    """An uploaded results file -> (results JSON bytes, {image name: png bytes}).

    Accepts the results .zip written by the script, or the bare results .json.
    """
    if raw[:2] != b"PK":
        return raw, {}
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile as exc:
        raise ValueError("The file is not a valid results package.") from exc
    with zf:
        infos = zf.infolist()
        if sum(i.file_size for i in infos) > 5 * MAX_ZIP_BYTES:
            raise ValueError("The results package is too large.")
        doc_name = next((i.filename for i in infos
                         if re.fullmatch(r"(?:[^/]+/)?Spotfire_Results_[A-Za-z0-9._-]+\.json", i.filename)), None)
        if doc_name is None:
            raise ValueError("The package has no Spotfire results file.")
        shots: dict[str, bytes] = {}
        for i in infos:
            name = i.filename.replace("\\", "/")
            m = _SHOT.match(name.split("/", 1)[1] if name.count("/") > 1 else name)
            if m and 0 < i.file_size <= MAX_IMAGE_BYTES:
                shots[m.group(1)] = zf.read(i)
        return zf.read(doc_name), shots


def store_upload(run_id: str, raw: bytes) -> dict:
    """Validate and store an uploaded results package. Returns the parsed results document."""
    if len(raw) > MAX_ZIP_BYTES:
        raise ValueError("The file is too large.")
    doc_bytes, shots = unpack_upload(raw)
    doc = parse_results(doc_bytes)
    if str(doc["run_id"]).strip() not in (run_id, _safe(run_id)):
        raise ValueError(f"This results file belongs to run {doc['run_id']}, not {run_id}.")
    d = screens_dir(run_id)
    if d.exists():
        for old in d.glob("*.png"):
            old.unlink()
    if shots:
        d.mkdir(parents=True, exist_ok=True)
        for name, data in shots.items():
            (d / name).write_bytes(data)
    dest = results_path(run_id)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(doc_bytes)
    return doc


def captures(doc: dict, run_id: str) -> list[dict]:
    """Screenshot groups of a results document whose images are stored: one per journey step."""
    out = []
    for c in doc.get("captures") or []:
        if not isinstance(c, dict):
            continue
        names = [Path(str(f)).name for f in c.get("files") or []]
        names = [n for n in names if screen_path(run_id, n)]
        if names:
            out.append({"journey": str(c.get("journey") or ""), "step": c.get("step"),
                        "filters": str(c.get("filters") or ""), "files": names})
    return out


# --------------------------------------------------------------------- read
def _clean_number(v: Any) -> Optional[str]:
    """Value text -> plain-number string, or None if blank. Raises ValueError if not a number."""
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if isinstance(v, bool):
        raise ValueError("not a number")
    if isinstance(v, (int, float)):
        try:
            return format(Decimal(str(v)), "f")
        except InvalidOperation as exc:
            raise ValueError("not a number") from exc
    s = str(v).strip().replace(",", "").replace(" ", "")
    for sym in ("$", "€", "£", "₹"):
        s = s.replace(sym, "")
    if s.startswith("(") and s.endswith(")"):
        s = "-" + s[1:-1]
    if to_decimal(s) is None:
        raise ValueError("not a plain number")
    return s


def parse_results(raw: bytes | str) -> dict:
    """Results file content -> dict. Raises ValueError with a readable reason."""
    try:
        doc = json.loads(raw.decode("utf-8-sig") if isinstance(raw, bytes) else raw)
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError("The file is not a valid results file.") from exc
    if not isinstance(doc, dict) or not doc.get("run_id") or not isinstance(doc.get("values"), list):
        raise ValueError("The file is not an AssureBI Spotfire results file.")
    return doc


def _run_id_of(path: Path) -> Optional[str]:
    try:
        return str(parse_results(path.read_bytes())["run_id"]).strip()
    except (OSError, ValueError):
        return None


def _candidate_files() -> list[Path]:
    base = inbox_dir()
    if not base.is_dir():
        return []
    files = list(base.glob("*.json")) + list(base.glob("*/*.json"))
    return sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)


def find_file(run_id: str) -> tuple[Optional[Path], list[str]]:
    """Newest inbox results file that names this run. (path, problems)"""
    problems: list[str] = []
    for p in _candidate_files():
        try:
            rid = parse_results(p.read_bytes())["run_id"]
        except OSError as exc:
            problems.append(f"{p.name}: cannot be read ({type(exc).__name__}).")
            continue
        except ValueError:
            continue
        if str(rid).strip() == _safe(run_id) or str(rid).strip() == run_id:
            return p, problems
    return None, problems


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def read_values(path: Path, plan: dict) -> dict[str, Any]:
    """Parse a results file against the plan.

    values: {key: plain-number string or None}; None = blank, failed or stale (never guessed).
    """
    expect = {r["key"]: r for r in plan_rows(plan)}
    values: dict[str, Optional[str]] = {k: None for k in expect}
    by: dict[str, str] = {}
    problems: list[str] = []
    seen: set[str] = set()
    doc = parse_results(path.read_bytes())
    runner = str(doc.get("executed_by") or "").strip()
    # level 2 evidence = read by the Tableau Desktop extension; anything else filled in a sheet is typed by a person
    evidence = "measured" if (doc.get("evidence_level") == 2 or runner.lower().startswith("tableau desktop extension")) \
        else ("manual" if runner else "")
    for n, row in enumerate(doc["values"], start=1):
        key = str(row.get("key") or "").strip() if isinstance(row, dict) else ""
        if not key:
            continue
        if key not in expect:
            problems.append(f"Entry {n}: '{key}' is not a step of this run's plan; ignored.")
            continue
        if key in seen:
            problems.append(f"Entry {n}: duplicate of '{key}'; the first one is used.")
            continue
        seen.add(key)
        e = expect[key]
        label = f"{e['measure']}, step {e['step']}"
        if str(row.get("filters") or "").strip() != e["filters"]:
            problems.append(f"{label}: the filters differ from the plan; value ignored.")
            continue
        if row.get("error"):
            problems.append(f"{label}: {row['error']}")
            continue
        try:
            values[key] = _clean_number(row.get("value"))
        except ValueError:
            problems.append(f"{label}: '{row.get('value')}' is not a plain number; treated as blank.")
        if runner:
            by[key] = runner
    missing = [k for k in expect if k not in seen]
    if missing:
        problems.append(f"{len(missing)} step value(s) of the plan are missing from the file.")
    filled = sum(1 for v in values.values() if v is not None)
    return {"values": values, "executedBy": by, "total": len(expect), "filled": filled, "problems": problems,
            "evidence": evidence}


def load_values(run_id: str, plan: dict) -> Optional[dict[str, Any]]:
    """Results file for this run from the inbox, or None if none has arrived yet."""
    path, _ = find_file(run_id)
    if path is None:
        return None
    out = read_values(path, plan)
    out.update(file=path.name, hash=file_hash(path),
               modified=dt.datetime.fromtimestamp(path.stat().st_mtime, dt.timezone.utc).isoformat(timespec="seconds"))
    return out
