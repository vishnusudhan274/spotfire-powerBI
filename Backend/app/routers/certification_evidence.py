"""
Gate grading for certification (Stage 7).

WHY THIS EXISTS
---------------
The certification page showed every stage as PASS even though Stage 5 (metric
parity) had a "Pending decision" (legacy defect) and a "Blocked" KPI, and Stage 6
(journey replay) was INCONCLUSIVE. That happens when a gate only asks
"did the stage finish running?" instead of "what were the results?".

This module grades a gate from the actual result verdicts, so a gate can only
PASS when every result is resolved and passing.

RULES (aligned with the implementation guide)
---------------------------------------------
  * FAIL     any result failed (a real mismatch).
  * PENDING  nothing failed, but at least one result is a pending decision,
             blocked / not executed, inconclusive, or missing.
  * PASS     every result passed AND the pass percentage reaches the threshold.

  A percentage threshold alone is NOT enough: with a 95% threshold, one pending
  decision among 20 results would still score 95% and slip through. So pending,
  blocked and inconclusive results always stop a gate from passing, whatever the
  score. The threshold only matters for deciding PASS vs FAIL when you allow a
  small share of non-critical results to be accepted exceptions (see
  accepted_exceptions below).

HOW TO USE
----------
  from app.certification_evidence import grade_gate

  graded = grade_gate(
      verdicts=[r["verdict"] for r in stage5_results],   # e.g. "PASS", "FAIL", "PENDING_DECISION", "BLOCKED"
      threshold_pct=100.0,
      accepted_exceptions=0,        # count of results with a DOCUMENTED, approved business decision
  )
  gate["status"]        = graded["status"]
  gate["scorePct"]      = graded["scorePct"]
  gate["failureReason"] = graded["failureReason"]
"""

from typing import Dict, Iterable, List

PASS_VERDICTS = {"PASS", "PASSED", "MATCH", "MATCHED", "OK", "WITHIN_TOLERANCE"}
FAIL_VERDICTS = {"FAIL", "FAILED", "MISMATCH", "MISMATCHED", "ERROR"}
# Everything else that is not clearly PASS or FAIL is unresolved:
#   PENDING, PENDING_DECISION, BLOCKED, NOT_EXECUTED, INCONCLUSIVE, SKIPPED, MISSING, None


def _norm(value) -> str:
    return str(value or "").strip().upper().replace(" ", "_").replace("-", "_")


def grade_gate(
    verdicts: Iterable,
    threshold_pct: float = 100.0,
    accepted_exceptions: int = 0,
) -> Dict:
    """
    Grade one gate from its result verdicts.

    accepted_exceptions: how many of the NON-passing results have a documented,
    approved business decision (for example a legacy defect the business owner
    decided to preserve). They stop blocking the gate but are still reported.
    """
    items: List[str] = [_norm(v) for v in verdicts]
    total = len(items)

    passed = sum(1 for v in items if v in PASS_VERDICTS)
    failed = sum(1 for v in items if v in FAIL_VERDICTS)
    unresolved = total - passed - failed

    if total == 0:
        return {
            "status": "PENDING",
            "scorePct": 0.0,
            "passed": 0,
            "failed": 0,
            "unresolved": 0,
            "total": 0,
            "failureReason": "No results exist yet for this stage.",
        }

    # Approved exceptions only relieve unresolved results, never real failures.
    relieved = min(max(accepted_exceptions, 0), unresolved)
    effective_unresolved = unresolved - relieved
    score = round(100.0 * (passed + relieved) / total, 1)

    if failed > 0:
        status = "FAIL"
        reason = f"{failed} of {total} result(s) failed."
    elif effective_unresolved > 0:
        status = "PENDING"
        reason = (
            f"{effective_unresolved} of {total} result(s) are pending a decision, "
            f"blocked, not executed or inconclusive."
        )
    elif score >= float(threshold_pct):
        status = "PASS"
        reason = None
    else:
        status = "FAIL"
        reason = f"Pass rate {score}% is below the {threshold_pct}% threshold."

    return {
        "status": status,
        "scorePct": score,
        "passed": passed,
        "failed": failed,
        "unresolved": unresolved,
        "total": total,
        "failureReason": reason,
    }