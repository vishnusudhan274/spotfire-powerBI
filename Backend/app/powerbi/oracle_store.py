"""Approved business oracle, saved per workbook snapshot.

The Business Oracle form in Stage 5 sends one definition per calculated metric
(expected value, allowed variance, approval status, ...). It is stored under
oracle_store/<tenant>/<application>/<snapshot>.json so every run on the same
uploaded workbook (Compare, Retest, Replay) uses it.

build_oracle_for_run() turns the definitions into query-keyed rows - the shape
stages.py already gives app.comparator - so Spotfire vs Power BI vs Oracle runs
unchanged. Rules:
  * only definitions with approval_status == APPROVED are used;
  * a definition is matched to a measure by object_id, else by metric name;
  * a measure with no approved definition stays parity-only (it can never PASS);
  * tolerance_pct on a definition becomes that measure's approved tolerance.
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

FORMAT_VERSION = "1.0"
REQUIRED = ("metric", "slice", "expected_value", "approval_status")
TOTAL_LABELS = ("", "total", "total (all rows)", "row count")


def _safe(part: Any) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", str(part))


def _path(tenant_id: str, application_id: str, snapshot_id: str) -> Path:
    base = Path(os.getenv("ASSUREBI_ORACLE_STORE") or str(BACKEND_ROOT / "oracle_store"))
    return base / _safe(tenant_id) / _safe(application_id) / f"{_safe(snapshot_id)}.json"


def _norm(x: Any) -> str:
    return re.sub(r"\s+parity$", "", str(x or "").strip().lower())


def _is_approved(d: dict) -> bool:
    return str(d.get("approval_status", "")).strip().upper() == "APPROVED"


def load_record(tenant_id: str, application_id: str, snapshot_id: str) -> Optional[dict]:
    p = _path(tenant_id, application_id, snapshot_id)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def has_oracle(tenant_id: str, application_id: str, snapshot_id: Optional[str]) -> bool:
    return bool(snapshot_id) and _path(tenant_id, application_id, snapshot_id).exists()


def save_oracle(tenant_id: str, application_id: str, snapshot_id: str,
                payload: Any, uploaded_by: str) -> dict:
    if not isinstance(payload, dict) or payload.get("format_version") != FORMAT_VERSION:
        raise ValueError('Oracle payload must have format_version "1.0".')
    defs = payload.get("definitions")
    if not isinstance(defs, list) or not defs:
        raise ValueError('Oracle payload needs a non-empty "definitions" list.')
    for i, d in enumerate(defs, 1):
        missing = [f for f in REQUIRED if f not in d] if isinstance(d, dict) else list(REQUIRED)
        if missing:
            raise ValueError(f"Definition {i} is missing: {', '.join(missing)}.")
        if to_decimal(d["expected_value"]) is None:
            raise ValueError(f"{d.get('metric')}: expected value '{d['expected_value']}' is not a "
                             "plain number (no commas, currency symbols or units).")
        tp = d.get("tolerance_pct")
        if tp not in (None, "") and (to_decimal(tp) is None or to_decimal(tp) < 0):
            raise ValueError(f"{d.get('metric')}: allowed variance must be a number of 0 or more.")
    # Maker-checker: an approved definition records who approved it. When no separate approver is
    # named, the person saving is the approver, and the definition is flagged self_approved.
    strict = (os.getenv("ASSUREBI_REQUIRE_SEPARATE_APPROVER") or "").strip().lower() in ("1", "true", "yes")
    for d in defs:
        if _is_approved(d):
            d["approved_by"] = str(d.get("approved_by") or uploaded_by).strip()
            d["self_approved"] = d["approved_by"].lower() == str(uploaded_by).strip().lower()
            if strict and d["self_approved"]:
                raise ValueError(f"{d.get('metric')}: the person who enters an oracle value cannot also approve it "
                                 "(ASSUREBI_REQUIRE_SEPARATE_APPROVER is on). Name a different approver.")
        else:
            d.pop("approved_by", None)
            d["self_approved"] = False
    prior = load_record(tenant_id, application_id, snapshot_id)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rec = {"format_version": FORMAT_VERSION, "uploaded_by": uploaded_by, "uploaded_at": now,
           "approval_ref": f"BUSINESS-ORACLE:{uploaded_by}:{now}",
           "version": (prior or {}).get("version", 0) + 1, "definitions": defs}
    p = _path(tenant_id, application_id, snapshot_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(rec, indent=2), encoding="utf-8")
    return {"definitions": len(defs), "approved": sum(1 for d in defs if _is_approved(d)),
            "selfApproved": sum(1 for d in defs if d.get("self_approved")),
            "version": rec["version"], "approvalRef": rec["approval_ref"]}


def build_oracle_for_run(tenant_id: str, application_id: str, snapshot_id: Optional[str],
                         plan: dict) -> tuple[Optional[dict], dict]:
    """(oracle keyed by query name, meta). meta also carries matched / unmatched /
    not_approved metric names and tolerance_by_query for the Compare stage."""
    rec = load_record(tenant_id, application_id, snapshot_id) if snapshot_id else None
    if not rec:
        return None, {}
    items = {q["item_id"]: q["item_name"] for q in plan["queries"]}
    blocked_items = {b["itemId"]: b["itemName"] for b in plan.get("blocked", [])}
    blocked_by_name = {_norm(n): i for i, n in blocked_items.items()}
    blocked_oracle: dict[str, str] = {}      # item id -> value typed for a blocked item (shown, never compared)
    by_name: dict[str, list[str]] = {}
    for iid, name in items.items():
        by_name.setdefault(_norm(name), []).append(iid)

    def resolve(d: dict) -> Optional[str]:
        oid = str(d.get("object_id") or "").strip()
        if oid in items:
            return oid
        hits = by_name.get(_norm(d.get("metric")), [])
        return hits[0] if len(hits) == 1 else None

    oracle: dict[str, list] = {}
    tol: dict[str, str] = {}
    matched, unmatched, not_approved = [], [], []
    for d in rec["definitions"]:
        name = str(d.get("metric"))
        if not _is_approved(d):
            not_approved.append(name)
            continue
        iid = resolve(d)
        if iid is None:
            unmatched.append(name)          # e.g. the calculation was blocked, so no measure exists
            bid = str(d.get("object_id") or "").strip()
            bid = bid if bid in blocked_items else blocked_by_name.get(_norm(d.get("metric")))
            if bid:                          # keep the typed value so the table can still show it
                blocked_oracle[bid] = str(d["expected_value"]).strip()
            continue
        matched.append(name)
        label = str(d.get("slice") or "").strip()
        value = str(d["expected_value"]).strip()
        pct = d.get("tolerance_pct")
        for q in plan["queries"]:
            if q["item_id"] != iid:
                continue
            hit = False
            if q["kind"] == "measure_total" and label.lower() in TOTAL_LABELS:
                oracle[q["name"]] = [{f"[{q['measure']}]": value}]
                hit = True
            elif q["kind"] == "table_rows" and label.lower() in TOTAL_LABELS:
                oracle[q["name"]] = [{"[Rows]": value}]      # same key as the source / Power BI row count
                hit = True
            elif q["kind"] == "measure_slice":
                prefix = f"{q['slice_col']}="
                if label.lower().startswith(prefix.lower()):
                    oracle.setdefault(q["name"], []).append(
                        {f"{q['table']}[{q['slice_col']}]": label[len(prefix):],
                         f"[{q['measure']}]": value})
                    hit = True
            if hit:
                # An approved definition with a blank variance is compared exactly (0), so a
                # matching value can PASS instead of staying INCONCLUSIVE on the unapproved default.
                tol[q["name"]] = str(pct) if pct not in (None, "") else "0"
    meta = {"approval_ref": rec["approval_ref"], "version": rec["version"],
            "matched": matched, "unmatched": unmatched, "not_approved": not_approved,
            "tolerance_by_query": tol, "blocked_oracle": blocked_oracle}
    return oracle, meta