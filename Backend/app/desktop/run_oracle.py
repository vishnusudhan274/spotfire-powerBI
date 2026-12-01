"""One oracle per run, shared by the comparator (Stage 5) and the journeys (Stage 6).

Stored per workbook snapshot under run_oracle_store/<tenant>/<application>/<snapshot>.json:

    run_decision   {choice: BASELINE | VERIFY, decided_by, role, note, decided_at, version}
    kpis           {item_id: {name, source: BASELINE | REFERENCE | FORMULA, formula, owner, critical,
                              confirmed_by, provenance, references: [{slice, value, tolerance_pct, row}]}}
    defects        {item_id: {name, first_seen, scopes[], decision: None | ACCEPT | CORRECT | LATER,
                              decided_by, decided_at, note, scope, corrected_formula}}
    defect_history archived defect decisions that were re-opened because the KPI's formula changed
    kpis[...].display_name  optional business name given together with a changed formula (the original name stays)
    version        changes ONLY when expected values change (so results can be marked stale)
    revision       changes on every write (audit)
    history        short audit trail

Old stores (powerbi/oracle_store.py and desktop/journey_oracle.py) are still read when no run
oracle exists for the snapshot, so existing runs keep working; nothing is migrated or deleted.

The run decision is explicit: an absent decision means "Not verified", never a silent baseline.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional

import pandas as pd

from app.comparator import to_decimal, values_match
from app.desktop import filters as FL
from app.desktop import verdict as V
from app.powerbi.config import BACKEND_ROOT
from app.powerbi.translator import Unsupported, evaluate_source, translate

FORMAT_VERSION = "2.0"
BASELINE, VERIFY = "BASELINE", "VERIFY"
SRC_BASELINE, SRC_REFERENCE, SRC_FORMULA = "BASELINE", "REFERENCE", "FORMULA"
TOTAL_LABELS = ("", "total", "total (all rows)", "all", "grand total", "overall")
MAX_SCOPES = 25


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _safe(part: Any) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", str(part))


def _path(tenant_id: str, application_id: str, snapshot_id: str) -> Path:
    base = Path(os.getenv("ASSUREBI_RUN_ORACLE_STORE") or str(BACKEND_ROOT / "run_oracle_store"))
    return base / _safe(tenant_id) / _safe(application_id) / f"{_safe(snapshot_id)}.json"


def norm_label(text: Any) -> str:
    """Slice label key: 'Region = EMEA' and 'region=emea' are the same slice."""
    t = str(text or "").strip()
    if t.lower() in TOTAL_LABELS:
        return "total"
    if "=" in t:
        col, _, val = t.partition("=")
        return f"{col.strip().lower()}={val.strip().lower()}"
    return t.lower()


def norm_expr(text: Any) -> str:
    return re.sub(r"\s+", "", str(text or "")).lower()


# ------------------------------------------------------------------ raw store
def load_raw(tenant_id: str, application_id: str, snapshot_id: Optional[str]) -> Optional[dict]:
    if not snapshot_id:
        return None
    p = _path(tenant_id, application_id, snapshot_id)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def _new_record() -> dict:
    return {"format_version": FORMAT_VERSION, "version": 1, "revision": 0, "run_decision": None,
            "kpis": {}, "defects": {}, "history": []}


def _write(tenant_id: str, application_id: str, snapshot_id: str, rec: dict, who: str, what: str,
           values_changed: bool) -> dict:
    rec["revision"] = int(rec.get("revision", 0)) + 1
    if values_changed:
        rec["version"] = int(rec.get("version", 1)) + 1
    rec["updated_at"] = _now()
    rec.setdefault("history", []).append({"at": rec["updated_at"], "by": who, "what": what,
                                          "version": rec["version"]})
    rec["history"] = rec["history"][-200:]
    p = _path(tenant_id, application_id, snapshot_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(rec, indent=2, default=str), encoding="utf-8")
    os.replace(tmp, p)
    return rec


def _edit(tenant_id: str, application_id: str, snapshot_id: str) -> dict:
    if not snapshot_id:
        raise ValueError("This run has no workbook snapshot.")
    return load_raw(tenant_id, application_id, snapshot_id) or _new_record()


def _need(value: Any, label: str) -> str:
    v = str(value or "").strip()
    if not v:
        raise ValueError(f"{label} is required.")
    return v


# ------------------------------------------------------------------ writers
def set_run_decision(tenant_id: str, application_id: str, snapshot_id: str, choice: str,
                     decided_by: str, role: str, note: str = "") -> dict:
    choice = str(choice or "").strip().upper()
    if choice not in (BASELINE, VERIFY):
        raise ValueError("Choose 'Continue with Spotfire baseline' or 'Verify with independent values'.")
    rec = _edit(tenant_id, application_id, snapshot_id)
    prior = rec.get("run_decision") or {}
    rec["run_decision"] = {"choice": choice, "decided_by": _need(decided_by, "Name"),
                           "role": _need(role, "Role"), "note": str(note or "").strip(),
                           "decided_at": _now()}
    changed = prior.get("choice") != choice
    rec["run_decision"]["version"] = int(rec.get("version", 1)) + (1 if changed else 0)
    return _write(tenant_id, application_id, snapshot_id, rec, decided_by, f"run decision {choice}", changed)


def _reopen_defect(rec: dict, item_id: str, k: dict, by: str) -> None:
    """The value this KPI is checked against has changed, so an earlier defect decision no longer applies.

    The old decision is archived (audit trail) and the defect is removed. The next compare creates a
    fresh, undecided defect if Spotfire/Power BI still disagree with the new value (so the pop-up opens
    again with the new numbers), and creates nothing if the new value now matches.
    """
    d = rec["defects"].pop(item_id, None)
    if d is not None:
        rec.setdefault("defect_history", []).append({**d, "reopened_at": _now(), "reopened_by": by})
        rec["defect_history"] = rec["defect_history"][-100:]
    if k.get("corrected"):               # the old "being corrected" state belongs to the old decision
        k["corrected"] = False
        k.pop("pre_correction", None)


def _apply_display_name(k: dict, display_name: Optional[str], original: Optional[str]) -> None:
    """Optional business name for a KPI whose formula was changed. The original Spotfire/Power BI name and the
    item id never change, so the link between Spotfire, Power BI and the oracle is kept. An empty name, or the
    original name itself, removes the display name."""
    dn = str(display_name or "").strip()
    if not dn or dn.lower() == str(original or "").strip().lower():
        k.pop("display_name", None)
    else:
        k["display_name"] = dn


def set_kpi_source(tenant_id: str, application_id: str, snapshot_id: str, item_id: str, name: str,
                   source: str, by: str, *, formula: Optional[str] = None, owner: str = "",
                   critical: Optional[bool] = None, provenance: Optional[dict] = None,
                   display_name: Optional[str] = None) -> dict:
    """display_name: None = leave the KPI's display name as it is; '' = remove it; text = set it (FORMULA only)."""
    source = str(source or "").strip().upper()
    if source not in (SRC_BASELINE, SRC_REFERENCE, SRC_FORMULA):
        raise ValueError("Source must be BASELINE, REFERENCE or FORMULA.")
    if source == SRC_FORMULA and not str(formula or "").strip():
        raise ValueError("A business formula is required for source FORMULA.")
    rec = _edit(tenant_id, application_id, snapshot_id)
    k = rec["kpis"].setdefault(item_id, {"name": name, "references": []})
    old = (k.get("source"), k.get("formula"))
    k.update(name=name, source=source, owner=owner or k.get("owner", ""),
             confirmed_by=_need(by, "Name"), confirmed_at=_now())
    if source == SRC_FORMULA:
        k["formula"] = str(formula).strip()
        if display_name is not None:
            _apply_display_name(k, display_name, name)
    else:
        k.pop("display_name", None)       # a renamed KPI only makes sense together with its business formula
    if critical is not None:
        k["critical"] = bool(critical)
    if provenance:
        k["provenance"] = provenance
    changed = old != (k["source"], k.get("formula"))
    if changed:
        _reopen_defect(rec, item_id, k, by)
    what = f"KPI {name}: source {source}"
    if k.get("display_name"):
        what += f" (shown as '{k['display_name']}')"
    return _write(tenant_id, application_id, snapshot_id, rec, by, what, changed)


def set_references(tenant_id: str, application_id: str, snapshot_id: str, item_id: str, name: str,
                   refs: list[dict], by: str, provenance: dict, owner: str = "") -> dict:
    """Replace the reference values of one KPI. Each ref: {slice, value, tolerance_pct?, row?}."""
    clean = []
    for r in refs:
        d = to_decimal(r.get("value"))
        if d is None:
            raise ValueError(f"{name}: '{r.get('value')}' is not a number.")
        tp = r.get("tolerance_pct")
        if tp not in (None, "") and (to_decimal(tp) is None or to_decimal(tp) < 0):
            raise ValueError(f"{name}: allowed variance must be a number of 0 or more.")
        clean.append({"slice": "Total" if norm_label(r.get("slice")) == "total" else str(r["slice"]).strip(),
                      "value": str(d), "tolerance_pct": None if tp in (None, "") else str(tp),
                      **({"row": r["row"]} if r.get("row") is not None else {})})
    if not clean:
        raise ValueError(f"{name}: no reference values to store.")
    rec = _edit(tenant_id, application_id, snapshot_id)
    k = rec["kpis"].setdefault(item_id, {"name": name})
    k.update(name=name, source=SRC_REFERENCE, references=clean, owner=owner or k.get("owner", ""),
             confirmed_by=_need(by, "Name"), confirmed_at=_now(),
             provenance={**provenance, "stored_at": _now()})
    k.pop("display_name", None)              # reference values describe the original KPI
    _reopen_defect(rec, item_id, k, by)      # new reference values: an earlier defect decision no longer applies
    return _write(tenant_id, application_id, snapshot_id, rec, by,
                  f"KPI {name}: {len(clean)} reference values ({provenance.get('source_type', '?')})", True)


def total_reference(cfg: dict) -> Optional[tuple]:
    """(value, tolerance_pct) of the Total reference value stored for a KPI config, whatever its current source is
    (it stays stored while the KPI is being corrected). None when no Total value exists."""
    for r in (cfg or {}).get("references", []):
        if norm_label(r.get("slice")) == "total":
            return str(r["value"]), r.get("tolerance_pct")
    return None


def commit_value(tenant_id: str, application_id: str, snapshot_id: str, item_id: str, name: str, value: Any,
                 by: str, *, formula: Optional[str] = None, tolerance_pct: Any = None, correction: bool = False,
                 display_name: Optional[str] = None, owner: str = "", note: str = "",
                 original_name: Optional[str] = None) -> dict:
    """Save a reference value and, optionally, the formula that gives it, in ONE write.

    The caller has already checked (assess_value) that the formula gives the value. Nothing is stored unless the
    whole write succeeds, so a half-saved state (value stored, formula not) cannot exist.

      no formula                  -> source REFERENCE (the Total value is replaced, other slices are kept)
      formula, correction=False   -> source FORMULA (the value agrees with Spotfire; the formula is business-defined)
      formula, correction=True    -> the value differs from Spotfire: the formula is the correction of the legacy
                                     defect (source FORMULA, corrected=True, defect decision CORRECT)

    An earlier defect decision no longer applies to a new value, so it is archived first. The first-seen data of
    the defect is kept, so the history of the KPI stays readable."""
    d = to_decimal(value)
    if d is None:
        raise ValueError(f"{name}: '{value}' is not a number.")
    if tolerance_pct not in (None, "") and (to_decimal(tolerance_pct) is None or to_decimal(tolerance_pct) < 0):
        raise ValueError(f"{name}: allowed variance must be a number of 0 or more.")
    f = str(formula or "").strip()
    if correction and not f:
        raise ValueError("A correction needs a formula.")
    rec = _edit(tenant_id, application_id, snapshot_id)
    k = rec["kpis"].setdefault(item_id, {"name": name, "references": []})
    old_defect = dict(rec["defects"].get(item_id) or {})
    _reopen_defect(rec, item_id, k, by)

    others = [r for r in k.get("references", []) if norm_label(r.get("slice")) != "total"]
    k.update(name=name, owner=owner or k.get("owner", ""), confirmed_by=_need(by, "Name"), confirmed_at=_now(),
             references=others + [{"slice": "Total", "value": str(d),
                                   "tolerance_pct": None if tolerance_pct in (None, "") else str(tolerance_pct)}],
             provenance={"source_type": "typed", "document": "Value typed in the run oracle", "owner": by,
                         "stored_at": _now()})
    if not f:
        k.update(source=SRC_REFERENCE)
        k.pop("formula", None)
        k.pop("display_name", None)
        what = f"KPI {name}: reference value {d}"
    else:
        k.update(source=SRC_FORMULA, formula=f)
        if display_name is not None:
            _apply_display_name(k, display_name, original_name or name)
        if correction:
            k["pre_correction"] = {"source": SRC_REFERENCE, "formula": None, "display_name": None}
            k["corrected"] = True
            rec["defects"][item_id] = {
                "item_id": item_id, "name": name, "first_seen": old_defect.get("first_seen") or _now(),
                "scopes": list(old_defect.get("scopes") or []), "decision": V.DEC_CORRECT,
                "decided_by": by, "decided_at": _now(), "note": str(note or "").strip(), "scope": "kpi",
                "corrected_formula": f,
                **({"first_value": old_defect["first_value"]} if old_defect.get("first_value") else {})}
            what = f"KPI {name}: value {d} with corrected formula"
        else:
            what = f"KPI {name}: value {d} with business formula"
    return _write(tenant_id, application_id, snapshot_id, rec, by, what, True)


def assess_value(rec: Optional[dict], item_id: str, measure: dict, tables: dict, index, payload: dict) -> dict:
    """Check a typed value (and optional formula) WITHOUT storing anything. Pure: used for the dialog's Check
    button and again by the commit, so the two always agree.

    payload: {value, formula?, tolerancePct?, mode: 'verify' | 'correction'}
    Result: {ok, problem, warning, spotfire, value, formulaTotal, matchesSpotfire, formulaMatchesValue,
             correction, supported, sameAsSpotfire, dax, daxNote}.  ok is True only when it may be saved."""
    table = measure["table"]
    df = tables[table]
    try:
        sv = evaluate_source(measure["expression"], df, table, index)
    except Unsupported:
        sv = None
    value_txt = str(payload.get("value") if payload.get("value") is not None else "").strip()
    formula = str(payload.get("formula") or "").strip()
    mode = str(payload.get("mode") or "verify").lower()
    out: dict = {"ok": False, "problem": None, "warning": None, "spotfire": None if sv is None else str(sv),
                 "value": value_txt or None, "formulaTotal": None, "matchesSpotfire": None,
                 "formulaMatchesValue": None, "correction": False, "supported": None, "sameAsSpotfire": False,
                 "dax": None, "daxNote": None}

    def stop(msg: str) -> dict:
        out["problem"] = msg
        return out

    d = to_decimal(value_txt)
    if d is None:
        return stop("Enter the value as a plain number (no commas, currency symbols or units).")
    tp = payload.get("tolerancePct")
    if tp in (None, ""):
        stored = total_reference(((rec or {}).get("kpis") or {}).get(item_id) or {})
        tp = stored[1] if stored else None
    if tp not in (None, "") and (to_decimal(tp) is None or to_decimal(tp) < 0):
        return stop("Allowed variance must be a number of 0 or more.")
    a_tol, r_tol = V._tol({"rel_pct": tp})
    if sv is not None:
        out["matchesSpotfire"] = values_match(d, sv, a_tol, r_tol)
    out["correction"] = bool(formula) and out["matchesSpotfire"] is not True
    if mode == "correction" and not formula and out["matchesSpotfire"] is not True:
        return stop("Your value differs from Spotfire. Give a formula that produces your value, or change the value.")

    if formula:
        chk = check_formula(formula, df, table, index)
        out["supported"] = chk["supported"]
        if not chk["supported"]:
            return stop(f"Not supported: {chk['reason']}")
        out["formulaTotal"] = chk.get("total")
        out["sameAsSpotfire"] = norm_expr(formula) == norm_expr(measure.get("expression"))
        tr, tr_err = None, ""
        try:
            tr = translate(formula, tables, index)
            out["dax"] = tr.dax
        except Unsupported as exc:
            tr_err = str(exc)
            out["daxNote"] = f"This formula cannot be built as a Power BI measure: {exc}"
        ft = to_decimal(chk.get("total"))
        if ft is None:
            return stop("The formula gives no value on the source rows.")
        out["formulaMatchesValue"] = values_match(d, ft, a_tol, r_tol)
        if not out["formulaMatchesValue"]:
            return stop(f"The formula gives {chk['total']}, but your value is {value_txt}. "
                        "Change the formula or the value.")
        if out["correction"]:
            if out["sameAsSpotfire"]:
                return stop("This formula is identical to the Spotfire expression, so it would not correct anything. "
                            "Change the formula.")
            if tr is None:
                return stop(f"Not supported as a Power BI measure: {tr_err}")
            if tr.table != table:
                return stop(f"The formula uses table '{tr.table}' but this KPI lives in '{table}'.")
        elif out["sameAsSpotfire"]:
            out["warning"] = "This formula is identical to the Spotfire expression, so it gives no independent evidence."
    out["ok"] = True
    return out


def note_defects(tenant_id: str, application_id: str, snapshot_id: Optional[str], found: list[dict]) -> dict:
    """Add defects found by a compare / replay to the shared list. Existing decisions are never touched,
    and nothing is written when there is nothing new (finding a defect is not an oracle change)."""
    if not snapshot_id or not found:
        return {}
    rec = _edit(tenant_id, application_id, snapshot_id)
    changed = False
    for f in found:
        d = rec["defects"].setdefault(f["item_id"], {
            "item_id": f["item_id"], "name": f.get("name", f["item_id"]), "first_seen": _now(),
            "scopes": [], "decision": None})
        scope = str(f.get("scope", ""))[:200]
        if scope and scope not in d["scopes"] and len(d["scopes"]) < MAX_SCOPES:
            d["scopes"].append(scope)
            changed = True
        if "first_value" not in d:
            d.update(first_value={k: f.get(k) for k in ("spotfire", "powerbi", "reference")})
            changed = True
    return _write(tenant_id, application_id, snapshot_id, rec, "system", "defects found", False) if changed else rec


def decide_defect(tenant_id: str, application_id: str, snapshot_id: str, item_id: str, decision: str,
                  by: str, note: str = "", corrected_formula: Optional[str] = None,
                  kpi_name: Optional[str] = None, original_name: Optional[str] = None) -> dict:
    decision = str(decision or "").strip().upper()
    if decision not in (V.DEC_ACCEPT, V.DEC_CORRECT, V.DEC_LATER):
        raise ValueError("Decision must be ACCEPT, CORRECT or LATER.")
    rec = _edit(tenant_id, application_id, snapshot_id)
    d = rec["defects"].get(item_id)
    if d is None:
        raise ValueError("No legacy defect is recorded for this KPI.")
    k = rec["kpis"].setdefault(item_id, {"name": d.get("name", item_id), "references": []})
    prior_decision = d.get("decision")
    # Changing the decision (e.g. Decide later -> Accept) changes the verdict of this KPI's rows, so it
    # must count as an oracle change: that bumps the version, the stored results are compared again
    # and the Results table shows the new status every time, not just the first time.
    values_changed = prior_decision != decision
    if decision == V.DEC_CORRECT:
        f = _need(corrected_formula, "The corrected formula")
        if (k.get("source"), k.get("formula"), k.get("corrected")) != (SRC_FORMULA, f, True):
            values_changed = True
        if not k.get("corrected"):       # remember what the KPI was checked against before the correction
            k["pre_correction"] = {"source": k.get("source", SRC_BASELINE), "formula": k.get("formula"),
                                   "display_name": k.get("display_name")}
        k.update(source=SRC_FORMULA, formula=f, corrected=True, confirmed_by=by, confirmed_at=_now())
        d["corrected_formula"] = f
        if kpi_name is not None:         # the owner renamed the KPI together with the corrected formula
            _apply_display_name(k, kpi_name, original_name or k.get("name") or d.get("name"))
    elif k.get("corrected"):             # moving away from a correction restores what was there before
        prev = k.pop("pre_correction", None) or {}
        k["corrected"] = False
        k["source"] = prev.get("source", SRC_BASELINE)
        if prev.get("display_name"):      # the name given with the correction goes away with it
            k["display_name"] = prev["display_name"]
        else:
            k.pop("display_name", None)
        if prev.get("formula"):
            k["formula"] = prev["formula"]
        else:
            k.pop("formula", None)
        d.pop("corrected_formula", None)
        values_changed = True
    d.update(decision=decision, decided_by=_need(by, "Name"), decided_at=_now(),
             note=str(note or "").strip(), scope="kpi")
    return _write(tenant_id, application_id, snapshot_id, rec, by,
                  f"defect {d['name']}: {decision}", values_changed)


# ------------------------------------------------------------------ effective view (new + legacy)
@dataclass
class Effective:
    choice: Optional[str] = None                  # BASELINE | VERIFY | None (not decided)
    decision: dict = field(default_factory=dict)
    version: int = 0
    kpis: dict = field(default_factory=dict)
    defects: dict = field(default_factory=dict)
    journey_refs: dict = field(default_factory=dict)   # legacy exact "journey|step|metric" -> {value, tol}
    legacy: bool = False

    @property
    def approval_ref(self) -> str:
        return f"RUN-ORACLE:v{self.version}"

    def open_defect_state(self, item_id: str) -> Optional[str]:
        d = self.defects.get(item_id)
        if not d:
            return None
        return {None: V.UNDECIDED, V.DEC_LATER: V.DEFERRED}.get(d.get("decision"))


def _legacy_item(plan: dict) -> dict:
    by: dict[str, list[str]] = {}
    for m in plan.get("measures", []):
        by.setdefault(re.sub(r"\s+parity$", "", m["itemName"].strip().lower()), []).append(m["itemId"])
    return by


def load_effective(tenant_id: str, application_id: str, snapshot_id: Optional[str],
                   plan: dict) -> Optional[Effective]:
    """The oracle the compare / replay should use, or None when there is nothing at all (then the old
    behaviour - ASSUREBI_ORACLE_FILE or parity-only - is unchanged)."""
    rec = load_raw(tenant_id, application_id, snapshot_id)
    eff = Effective()
    if rec:
        dec = rec.get("run_decision") or {}
        eff.choice, eff.decision = dec.get("choice"), dec
        eff.version = int(rec.get("version", 1))
        eff.kpis = {k: dict(v) for k, v in rec.get("kpis", {}).items()}
        eff.defects = dict(rec.get("defects", {}))
    # old stores: only used to fill what the new record does not have
    from app.desktop import journey_oracle as JO
    from app.powerbi import oracle_store as OS
    old = OS.load_record(tenant_id, application_id, snapshot_id) if snapshot_id else None
    jo, jo_meta = JO.approved_lookup(tenant_id, application_id, snapshot_id)
    if old:
        names = _legacy_item(plan)
        ids = {m["itemId"] for m in plan.get("measures", [])}
        for d in old.get("definitions", []):
            if str(d.get("approval_status", "")).strip().upper() != "APPROVED":
                continue
            oid = str(d.get("object_id") or "").strip()
            hits = [oid] if oid in ids else names.get(re.sub(r"\s+parity$", "", str(d.get("metric", "")).strip().lower()), [])
            if len(hits) != 1:
                continue                                  # blocked / ambiguous: nothing to compare it with
            iid = hits[0]
            if rec and iid in (rec.get("kpis") or {}):
                continue                                  # the run oracle wins over the old form
            k = eff.kpis.setdefault(iid, {
                "name": d.get("metric"), "source": SRC_REFERENCE, "references": [],
                "provenance": {"source_type": "legacy_form", "document": "Business Oracle form",
                               "owner": d.get("approved_by", ""), "date": old.get("uploaded_at")}})
            k["references"].append({"slice": "Total" if norm_label(d.get("slice")) == "total" else d.get("slice"),
                                    "value": str(d["expected_value"]).strip(),
                                    "tolerance_pct": d.get("tolerance_pct")})
        eff.version = max(eff.version, int(old.get("version", 1)))
        eff.legacy = True
    if jo:
        eff.journey_refs = {k: {"value": str(e["expected_value"]), "tol": e.get("tolerance_pct")} for k, e in jo.items()}
        eff.version = max(eff.version, int(jo_meta.get("version", 1)))
        eff.legacy = True
    if eff.choice is None and eff.legacy:
        eff.choice, eff.decision = VERIFY, {"legacy": True, "note": "Values from the earlier Oracle forms."}
    if not rec and not eff.legacy:
        return None
    return eff


def reference_total(rec: Optional[dict], item_id: str) -> Optional[tuple]:
    """The reference value (for the Total slice) the owner typed or uploaded for this KPI, as (value, tolerance_pct).
    It stays stored while the KPI is being corrected, so a corrected formula can be held against it."""
    k = ((rec or {}).get("kpis") or {}).get(item_id) or {}
    src = (k.get("pre_correction") or {}).get("source") if k.get("corrected") else k.get("source")
    if src != SRC_REFERENCE:
        return None
    for r in k.get("references", []):
        if norm_label(r.get("slice")) == "total":
            return str(r["value"]), r.get("tolerance_pct")
    return None


# ------------------------------------------------------------------ formulas
def check_formula(expression: str, df: pd.DataFrame, table: str, index) -> dict:
    """Can the existing evaluator compute this business formula? (translator.evaluate_source)
    It accepts Sum/Count/DistinctCount/Avg/Min/Max of [columns] of ONE table combined with
    + - * / ( ) and numbers. Anything else (OVER, THEN, If, cross-table) is reported 'not supported'."""
    try:
        v = evaluate_source(expression, df, table, index)
    except Unsupported as exc:
        return {"supported": False, "reason": str(exc)}
    except Exception as exc:  # noqa: BLE001
        return {"supported": False, "reason": f"Could not be evaluated: {exc}"}
    return {"supported": True, "total": None if v is None else str(v)}


# ------------------------------------------------------------------ reference resolver
@dataclass
class Ref:
    value: Optional[str] = None
    evidence: Optional[str] = None        # INDEPENDENT | BUSINESS_DEFINED | None (baseline)
    tol_pct: Optional[str] = None
    corrected: bool = False
    note: str = ""
    basis: str = ""                       # 'reference slice' | 'formula' | 'parity'


def slice_label_of_filters(filters: list[dict]) -> Optional[str]:
    """The uploaded-slice label a journey step's filter state corresponds to, or None when it is not
    exactly one equality filter (brief 4F: a reference slice applies only on an exact match)."""
    if not filters:
        return "Total"
    if len(filters) == 1 and FL.op_of(filters[0]) == FL.EQ:
        return f"{filters[0]['col']}={filters[0]['value']}"
    return None


def resolve_reference(eff: Optional[Effective], item_id: str, *, expression: str, table: str,
                      df: pd.DataFrame, index, label: Optional[str],
                      journey_key: Optional[str] = None) -> Ref:
    """What this value is checked against. Priority: exact legacy journey value, reference slice,
    business formula, otherwise nothing (baseline / parity)."""
    if eff is None:
        return Ref(basis="parity")
    if journey_key and journey_key in eff.journey_refs:
        e = eff.journey_refs[journey_key]
        return Ref(e["value"], V.INDEPENDENT, e.get("tol"), basis="reference slice")
    cfg = eff.kpis.get(item_id) or {}
    src = cfg.get("source", SRC_BASELINE)
    if src == SRC_REFERENCE:
        want = norm_label(label) if label is not None else None
        for r in cfg.get("references", []):
            if want is not None and norm_label(r.get("slice")) == want:
                return Ref(str(r["value"]), V.INDEPENDENT, r.get("tolerance_pct"), basis="reference slice")
        return Ref(basis="parity", note="" if label is not None else "No reference value for this filter state.")
    if src == SRC_FORMULA and cfg.get("formula"):
        corrected = bool(cfg.get("corrected"))
        if norm_expr(cfg["formula"]) == norm_expr(expression) and not corrected:
            return Ref(basis="parity", note="The business formula is identical to the Spotfire expression, "
                                            "so it gives no independent evidence.")
        if len(df) == 0:
            return Ref(basis="parity")
        try:
            v = evaluate_source(cfg["formula"], df, table, index)
        except Unsupported:
            return Ref(basis="parity", note="The business formula is not supported here; baseline used.")
        if v is None:
            return Ref(basis="parity")
        return Ref(str(v), V.BUSINESS_DEFINED, None, corrected, basis="formula")
    return Ref(basis="parity")


# ------------------------------------------------------------------ sign-off
def signoff_blockers(rec: Optional[dict], failed_count: int = 0, rule_failures: int = 0) -> dict:
    """Why the run cannot be signed off yet, and the documented exceptions it will carry (brief 4G)."""
    rec = rec or {}
    blockers: list[str] = []
    exceptions: list[dict] = []
    if not rec.get("run_decision"):
        blockers.append("The run decision has not been made (baseline or independent verification).")
    for item_id, d in (rec.get("defects") or {}).items():
        dec = d.get("decision")
        if dec in (None, V.DEC_LATER):
            blockers.append(f"Legacy defect in '{d.get('name', item_id)}' is "
                            f"{'deferred' if dec else 'not decided'}.")
        elif dec == V.DEC_ACCEPT:
            exceptions.append({"kpi": d.get("name", item_id), "decision": "Accepted deviation",
                               "decided_by": d.get("decided_by"), "decided_at": d.get("decided_at"),
                               "note": d.get("note", ""), "scope": d.get("scope", "kpi")})
        elif dec == V.DEC_CORRECT:
            exceptions.append({"kpi": d.get("name", item_id), "decision": "Corrected (new oracle)",
                               "decided_by": d.get("decided_by"), "decided_at": d.get("decided_at"),
                               "note": d.get("note", ""), "scope": d.get("scope", "kpi")})
    if failed_count:
        blockers.append(f"{failed_count} result(s) where Spotfire and Power BI differ must be fixed.")
    if rule_failures:
        blockers.append(f"{rule_failures} consistency rule(s) failed.")
    return {"canSignOff": not blockers, "blockers": blockers, "exceptions": exceptions,
            "oracleVersion": rec.get("version")}


def is_stale(result_oracle_version: Any, current_version: Any) -> bool:
    """A stored result is stale when it was compared under an older oracle version."""
    try:
        return int(result_oracle_version) != int(current_version)
    except (TypeError, ValueError):
        return result_oracle_version is None and current_version not in (None, 0)