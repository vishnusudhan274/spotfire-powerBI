"""Verdict for ONE value: Spotfire vs Power BI, optionally against an independent reference.

Pure functions (no DB, no network). Used by the comparator (results.compare_metrics) and by the
journey replay (results.replay_journeys) so both give the same answer for the same three values.

Rules (brief 4D / 4E):
  Spotfire != Power BI                         -> FAIL   "Differs by X (Y%)"
  agree, reference matches                     -> PASS   evidence = Independent / Business-defined
  agree, no reference (baseline)               -> PASS   evidence = Baseline ("matches accepted baseline")
  agree, but both differ from the reference    -> LEGACY DEFECT (never FAIL: a defect must not stop the run)
        decision ACCEPT   -> PASS, documented exception, Power BI must keep reproducing Spotfire
        decision CORRECT  -> the corrected formula is the reference: Power BI must match it;
                             until it does the result is stale (INCONCLUSIVE), never PASS
        decision LATER / none -> INCONCLUSIVE "pending decision"
  No run decision yet                          -> agree = INCONCLUSIVE / Not verified (never PASS)

Statuses stay inside PASS / FAIL / BLOCKED / INCONCLUSIVE because the persistence layer and the
journey cascade only know those. INCONCLUSIVE does not stop a journey; FAIL and BLOCKED do.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any, Optional

from app.comparator import FAIL, BLOCKED, INCONCLUSIVE, PASS, to_decimal, values_match

INDEPENDENT, BUSINESS_DEFINED, BASELINE, NOT_VERIFIED = (
    "INDEPENDENT", "BUSINESS_DEFINED", "BASELINE", "NOT_VERIFIED")
EVIDENCE_LABEL = {
    INDEPENDENT: "Independent (reference value)",
    BUSINESS_DEFINED: "Business-defined (formula)",
    BASELINE: "Baseline (matches accepted Spotfire)",
    NOT_VERIFIED: "Not verified",
}
DEFAULT_ABS_TOL = "0.01"       # same strict default the comparator has always used
DEFAULT_REL_PCT = "0"

# defect_state values
UNDECIDED, ACCEPTED, CORRECTING, DEFERRED = "UNDECIDED", "ACCEPTED", "CORRECTING", "DEFERRED"
DEC_ACCEPT, DEC_CORRECT, DEC_LATER = "ACCEPT", "CORRECT", "LATER"


def _fmt(d: Decimal) -> str:
    text = format(d.normalize(), "f")
    return "0" if text in ("-0", "") else text


def diff_text(spotfire: Any, powerbi: Any) -> str:
    """'Differs by 0.06 (2.06%)' - the percentage is of the Spotfire value; zero Spotfire = 100%."""
    s, t = to_decimal(spotfire), to_decimal(powerbi)
    if s is None or t is None:
        return "Cannot be compared"
    d = abs(t - s)
    pct = (d / abs(s) * 100) if s != 0 else (Decimal(100) if d != 0 else Decimal(0))
    return f"Differs by {_fmt(d)} ({pct.quantize(Decimal('0.01'))}%)"


def _diffs(a: Optional[Decimal], b: Optional[Decimal]) -> tuple[Optional[str], Optional[str]]:
    if a is None or b is None:
        return None, None
    d = abs(b - a)
    pct = (d / abs(a) * 100) if a != 0 else (Decimal(100) if d != 0 else Decimal(0))
    return _fmt(d), str(pct.quantize(Decimal("0.01")))


def _tol(tol: Optional[dict]) -> tuple[Decimal, Decimal]:
    tol = tol or {}
    a = to_decimal(tol.get("abs"))
    r = to_decimal(tol.get("rel_pct"))
    return (a if a is not None and a >= 0 else Decimal(DEFAULT_ABS_TOL),
            r if r is not None and r >= 0 else Decimal(DEFAULT_REL_PCT))


def _result(status: str, cls: str, reason: str, evidence: str, s, t, ref=None, **extra) -> dict:
    s_d, t_d, r_d = to_decimal(s), to_decimal(t), to_decimal(ref)
    absd, pct = _diffs(s_d, t_d)          # always Spotfire vs Power BI (the reference has its own field)
    return {"status": status, "cls": cls, "reason": reason, "evidence": evidence,
            "evidence_label": EVIDENCE_LABEL[evidence],
            "diff_text": diff_text(s, t) if (s_d is not None and t_d is not None) else None,
            "abs_diff": absd, "rel_pct": pct, "defect": False, "defect_state": None,
            "reference": None if r_d is None else _fmt(r_d), **extra}


def adjudicate(spotfire: Any, powerbi: Any, *, reference: Any = None, reference_evidence: Optional[str] = None,
               tol: Optional[dict] = None, run_choice: Optional[str] = None,
               defect_decision: Optional[str] = None, corrected: bool = False,
               kpi_defect_open: Optional[str] = None, kpi_note: str = "") -> dict:
    """run_choice: 'BASELINE' | 'VERIFY' | None (not decided yet).
    reference_evidence: INDEPENDENT | BUSINESS_DEFINED when a reference value exists.
    corrected: the reference IS the corrected formula chosen by the owner for a legacy defect.
    kpi_defect_open: UNDECIDED / DEFERRED when this KPI already has an open legacy defect elsewhere
        (e.g. in its total) and this value has no reference of its own: it shows 'pending decision'."""
    s, t, r = to_decimal(spotfire), to_decimal(powerbi), to_decimal(reference)
    note = f" {kpi_note}" if kpi_note else ""
    if s is None or t is None:
        return _result(BLOCKED, "RESULT_MISSING",
                       "A Spotfire or Power BI value is missing or not numeric." + note, NOT_VERIFIED, s, t)
    a_tol, r_tol = _tol(tol)
    same = lambda x, y: values_match(x, y, a_tol, r_tol)          # noqa: E731
    have_ref = r is not None and reference_evidence in (INDEPENDENT, BUSINESS_DEFINED)
    ev = reference_evidence if have_ref else None

    # ---- the owner chose to correct a legacy defect: Power BI must match the corrected value -------
    if corrected and have_ref:
        if same(r, t):
            return _result(PASS, "LEGACY_DEFECT_CORRECTED",
                           f"Power BI matches the corrected value {_fmt(r)}. Spotfire shows {_fmt(s)}, which was "
                           "recorded as a legacy defect and corrected.", ev, s, t, r,
                           defect=True, defect_state=CORRECTING, exception=True)
        if same(s, t):
            return _result(INCONCLUSIVE, "STALE_AFTER_CORRECTION",
                           f"The corrected value is {_fmt(r)} but Power BI still shows {_fmt(t)}. "
                           "Update the Power BI measure and run again.", ev, s, t, r,
                           defect=True, defect_state=CORRECTING)
        return _result(FAIL, "CORRECTED_MISMATCH",
                       f"Power BI shows {_fmt(t)}, the corrected value is {_fmt(r)}.", ev, s, t, r,
                       defect=True, defect_state=CORRECTING)

    # ---- Spotfire and Power BI disagree: always a failure to fix -----------------------------------
    if not same(s, t):
        if have_ref and same(r, s):
            cls, why = "MIGRATION_DEFECT", "Spotfire matches the reference; Power BI does not."
        elif have_ref and same(r, t):
            cls, why = "POSSIBLE_SOURCE_DEFECT", ("Power BI matches the reference; Spotfire does not. "
                                                  "The business owner should confirm.")
        elif have_ref:
            cls, why = "NEEDS_BUSINESS_REVIEW", "Neither Spotfire nor Power BI matches the reference."
        else:
            cls, why = "PARITY_MISMATCH", "Spotfire and Power BI differ."
        return _result(FAIL, cls, f"{diff_text(s, t)}. Spotfire {_fmt(s)}, Power BI {_fmt(t)}. {why}{note}",
                       ev or NOT_VERIFIED, s, t, r if have_ref else None)

    # ---- Spotfire and Power BI agree ---------------------------------------------------------------
    if run_choice is None:
        return _result(INCONCLUSIVE, "RUN_DECISION_REQUIRED",
                       "Spotfire and Power BI agree, but the run has no decision yet: choose 'Continue with "
                       "Spotfire baseline' or 'Verify with independent values'." + note, NOT_VERIFIED, s, t)
    if not have_ref and kpi_defect_open in (UNDECIDED, DEFERRED):
        return _result(INCONCLUSIVE, "LEGACY_DEFECT_PENDING",
                       "Pending decision: this KPI has a legacy defect that has not been decided yet, so a match "
                       "with the Spotfire baseline cannot be called a pass." + note, NOT_VERIFIED, s, t,
                       defect=True, defect_state=kpi_defect_open)
    if not have_ref:
        return _result(PASS, "BASELINE_MATCH",
                       f"Power BI matches the accepted Spotfire baseline ({_fmt(s)})." + note, BASELINE, s, t)
    if same(r, s):
        what = "reference value" if ev == INDEPENDENT else "business formula"
        return _result(PASS, "MATCH_ALL", f"Spotfire, Power BI and the {what} agree ({_fmt(r)}).", ev, s, t, r)

    # both agree with each other, both differ from the reference: legacy defect
    msg = (f"Spotfire and Power BI both show {_fmt(s)} but the "
           f"{'reference value' if ev == INDEPENDENT else 'business formula'} gives {_fmt(r)} "
           f"({diff_text(r, s).replace('Differs by', 'differs by')}).")
    if defect_decision == DEC_ACCEPT:
        return _result(PASS, "LEGACY_DEFECT_ACCEPTED",
                       msg + " Accepted deviation: Power BI reproduces Spotfire.", BASELINE, s, t, r,
                       defect=True, defect_state=ACCEPTED, exception=True)
    state = DEFERRED if defect_decision == DEC_LATER else UNDECIDED
    return _result(INCONCLUSIVE, "LEGACY_DEFECT_COPIED", msg + " Pending decision.", ev, s, t, r,
                   defect=True, defect_state=state)
