"""Business Oracle for user journeys, saved per workbook snapshot.

The Journey Oracle form (Stage 6) asks, for every journey step and metric, the value the
business expects once that step's filters are applied. Entries are stored under
journey_oracle_store/<tenant>/<application>/<snapshot>.json so every run on the same
workbook uses them (Replay, Retest).

An entry is identified by journey id + step number + metric id. These are produced
deterministically by app.desktop.plan.build_journeys, so the same workbook always gives the
same keys. Only entries with approval_status == APPROVED are used by the replay.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from app.comparator import to_decimal
from app.powerbi.config import BACKEND_ROOT

REQUIRED = ("journey_id", "step_number", "metric_id", "expected_value")


def _safe(part: Any) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", str(part))


def _path(tenant_id: str, application_id: str, snapshot_id: str) -> Path:
    base = Path(os.getenv("ASSUREBI_JOURNEY_ORACLE_STORE") or str(BACKEND_ROOT / "journey_oracle_store"))
    return base / _safe(tenant_id) / _safe(application_id) / f"{_safe(snapshot_id)}.json"


def entry_key(journey_id: Any, step_number: Any, metric_id: Any) -> str:
    return f"{journey_id}|{int(step_number)}|{metric_id}"


def _is_approved(e: dict) -> bool:
    return str(e.get("approval_status", "")).strip().upper() == "APPROVED"


def load_record(tenant_id: str, application_id: str, snapshot_id: Optional[str]) -> Optional[dict]:
    if not snapshot_id:
        return None
    p = _path(tenant_id, application_id, snapshot_id)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def save(tenant_id: str, application_id: str, snapshot_id: str, entries: Any, uploaded_by: str) -> dict:
    """Validate and store the form values. Replaces the previous set for this snapshot."""
    if not isinstance(entries, list) or not entries:
        raise ValueError("Enter an expected value for at least one journey step.")
    clean: list[dict] = []
    for i, e in enumerate(entries, 1):
        if not isinstance(e, dict):
            raise ValueError(f"Entry {i} is not valid.")
        missing = [f for f in REQUIRED if e.get(f) in (None, "")]
        if missing:
            raise ValueError(f"Entry {i} is missing: {', '.join(missing)}.")
        label = e.get("metric") or e.get("metric_id")
        value = str(e["expected_value"]).strip()
        if to_decimal(value) is None:
            raise ValueError(f"{label}: expected value '{value}' is not a plain number "
                             "(no commas, currency symbols or units). Put the unit in the Unit field.")
        tp = e.get("tolerance_pct")
        if tp not in (None, "") and (to_decimal(tp) is None or to_decimal(tp) < 0):
            raise ValueError(f"{label}: allowed variance must be a number of 0 or more.")
        try:
            int(e["step_number"])
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{label}: step number is not valid.") from exc
        clean.append({**e, "expected_value": value,
                      "approval_status": str(e.get("approval_status") or "PENDING_APPROVAL").upper()})

    prior = load_record(tenant_id, application_id, snapshot_id)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rec = {"format_version": "1.0", "uploaded_by": uploaded_by, "uploaded_at": now,
           "approval_ref": f"JOURNEY-ORACLE:{uploaded_by}:{now}",
           "version": (prior or {}).get("version", 0) + 1, "entries": clean}
    p = _path(tenant_id, application_id, snapshot_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(rec, indent=2), encoding="utf-8")
    return {"entries": len(clean), "approved": sum(1 for e in clean if _is_approved(e)),
            "version": rec["version"], "approvalRef": rec["approval_ref"]}


def approved_lookup(tenant_id: str, application_id: str,
                    snapshot_id: Optional[str]) -> tuple[dict[str, dict], dict]:
    """({entry_key: entry} of approved entries, meta with approval_ref / version)."""
    rec = load_record(tenant_id, application_id, snapshot_id)
    if not rec:
        return {}, {}
    out = {entry_key(e["journey_id"], e["step_number"], e["metric_id"]): e
           for e in rec["entries"] if _is_approved(e)}
    return out, {"approval_ref": rec["approval_ref"], "version": rec["version"]}
