"""
Journey comparison engine.

Each journey step validates TWO independent things:

1. BEHAVIOR  - did the Power BI action produce the expected state?
2. METRIC    - after the action, does the Power BI KPI match the expected
               value (Decimal + tolerance)?

Metric comparison is delegated to app.comparator (three-way:
Spotfire vs Power BI vs approved ORACLE). A metric can only PASS when an
approved oracle exists (oracle_value AND approval_ref) and all three agree.
Without an approved oracle the result is parity-only and can never PASS.

Every metric result exposes:

    spotfire_value   (source)
    powerbi_value    (target)
    oracle_value     (approved reference)
    status
    reason

If a step FAILS or is BLOCKED, later sequential steps become BLOCKED
(but still show their Spotfire / oracle values).

Optional per-metric fields in the expected file:
    display_decimals   decimals Power BI displays; Spotfire/oracle are rounded
                       half-up to it before comparing.
Optional per-step field:
    state_match        "exact" (default) or "contains" for the behavior check.

A metric with no Spotfire value can never PASS (capped at INCONCLUSIVE).
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Dict, List, Optional

from app.comparator import compare_metric as _compare_three_way
from app.comparator import to_decimal


# ============================================================================
# Helpers
# ============================================================================

def _s(value: Any) -> Optional[str]:
    return str(value) if value is not None else None


def _normalize_behavior(value: Any) -> str:
    if value is None:
        return ""
    return " ".join(str(value).split()).strip().lower()


def _behavior_matches(expected: Any, actual: Any, mode: str = "exact") -> bool:
    """mode "exact" (default) or "contains".

    "contains" is for states read from a whole visual container, whose text
    can include more than the title (e.g. title + value)."""
    if expected is None or actual is None:
        return expected is None and actual is None
    exp, act = _normalize_behavior(expected), _normalize_behavior(actual)
    if str(mode).lower() == "contains":
        return exp in act
    return exp == act


def _display_decimals(metric: Dict[str, Any]) -> Optional[int]:
    """Number of decimals Power BI displays for this metric, if declared."""
    raw = metric.get("display_decimals")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        decimals = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return decimals if 0 <= decimals <= 15 else None


def _quantize(value: Any, decimals: Optional[int]) -> Any:
    """Round a reference value (Spotfire / oracle) HALF_UP to the precision
    Power BI actually displays. Without this, a card showing 1234.5679 can
    never equal a full-precision 1234.56789012 under an approved tolerance of
    zero. Decimal only; on any problem the value is returned unchanged."""
    if decimals is None or not _present(value):
        return value
    number = to_decimal(value)
    if number is None:
        return value
    try:
        return str(number.quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_UP))
    except InvalidOperation:
        return value


def _metric_row(
    step_number: int,
    metric: Dict[str, Any],
    *,
    powerbi_value: Any,
    status: str,
    reason: str,
    classification: str = "UNCLASSIFIED",
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build one user-facing metric result.

    oracle_value is reported exactly as supplied. It is NOT silently replaced
    by the Spotfire value any more: a missing oracle must stay visible.
    """
    metric_id = metric["metric_id"]
    spotfire = metric.get("spotfire_value")
    oracle = metric.get("oracle_value")

    row = {
        "metric_id": metric_id,
        "metric_name": metric.get("metric_name", metric_id),
        "category": metric.get("category", "Journey"),
        "unit": metric.get("unit", ""),
        "filter_state": metric.get("filter_state", ""),

        # main user-facing fields
        "spotfire_value": _s(spotfire),
        "powerbi_value": _s(powerbi_value),
        "oracle_value": _s(oracle),
        "status": status,
        "reason": reason,

        # compatibility fields
        "source_value": _s(spotfire),
        "target_value": _s(powerbi_value),
        "expected_value": _s(oracle),

        "classification": classification,
        "step_number": step_number,
    }
    if extra:
        row.update(extra)
    return row


def _blocked_metrics(
    expected: Optional[Dict[str, Any]],
    step_number: int,
    reason: str,
) -> List[Dict[str, Any]]:
    """Metric rows for a step that could not run (Power BI value is None)."""
    if not expected:
        return []
    return [
        _metric_row(
            step_number,
            metric,
            powerbi_value=None,
            status="BLOCKED",
            reason=reason,
        )
        for metric in expected.get("metrics", [])
    ]


def _present(value: Any) -> bool:
    """True for a non-empty supplied value."""
    return value is not None and str(value).strip() != ""


# ============================================================================
# Metric comparison
# ============================================================================

def compare_metric(
    *,
    step_number: int,
    metric: Dict[str, Any],
    actual_value: Any,
) -> Dict[str, Any]:
    """
    Compare one Power BI metric using the three-way comparator.

    * Approved oracle (oracle_value + approval_ref) -> THREE_WAY. Only this
      mode can PASS.
    * Otherwise -> PARITY_ONLY (Spotfire vs Power BI). Never PASS; a match is
      INCONCLUSIVE because agreement with the legacy tool is not proof.
    * Tolerance: tolerance_pct (percent) and absolute_tolerance. If the
      metric defines neither, the comparator's strict default applies and a
      would-be PASS is capped at INCONCLUSIVE.
    """

    spotfire_value = metric.get("spotfire_value")
    oracle_value = metric.get("oracle_value")
    approval_ref = metric.get("approval_ref")

    # ---- Power BI value missing --------------------------------------------
    if actual_value is None:
        return _metric_row(
            step_number, metric,
            powerbi_value=None,
            status="BLOCKED",
            reason=(
                "Metric comparison is blocked because the Power BI "
                "target value was not captured."
            ),
            classification="RESULT_MISSING",
        )

    # ---- run oracle: evidence-tagged verdict (verdict.adjudicate) -----------------
    # Set by results.replay_journeys when a run oracle exists. Without it, nothing below changes.
    adj = metric.get("adjudicate")
    if adj is not None:
        from app.desktop import verdict as _V
        v = _V.adjudicate(spotfire_value, actual_value, **adj)
        return _metric_row(
            step_number, metric, powerbi_value=actual_value, status=v["status"], reason=v["reason"],
            classification=v["cls"],
            extra={"absolute_diff": v["abs_diff"], "relative_diff_pct": v["rel_pct"],
                   "evidence": v["evidence"], "evidence_label": v["evidence_label"],
                   "diff_text": v["diff_text"], "defect": v["defect"], "defect_state": v["defect_state"],
                   "exception": v.get("exception", False), "reference_value": v["reference"],
                   "item_id": metric.get("item_id")})

    # ---- floats are rejected on purpose (precision) -------------------------
    for label, raw in (
        ("Power BI", actual_value),
        ("Spotfire", spotfire_value),
        ("oracle", oracle_value),
    ):
        if isinstance(raw, float):
            return _metric_row(
                step_number, metric,
                powerbi_value=actual_value,
                status="BLOCKED",
                reason=(
                    f"The {label} value is a float. Floats are not allowed "
                    "in journey metric comparison; supply a string or Decimal."
                ),
                classification="INVALID_VALUE",
            )

    # ---- every supplied value must be numeric --------------------------------
    for label, raw in (
        ("Power BI", actual_value),
        ("Spotfire", spotfire_value),
        ("oracle", oracle_value),
    ):
        if _present(raw) and to_decimal(raw) is None:
            return _metric_row(
                step_number, metric,
                powerbi_value=actual_value,
                status="BLOCKED",
                reason=f"The {label} value '{raw}' is not a valid finite number.",
                classification="INVALID_VALUE",
            )

    oracle_approved = _present(oracle_value) and _present(approval_ref)
    has_spotfire = _present(spotfire_value)

    if not has_spotfire and not oracle_approved:
        return _metric_row(
            step_number, metric,
            powerbi_value=actual_value,
            status="BLOCKED",
            reason=(
                "Metric comparison is blocked because neither an approved "
                "oracle value nor a Spotfire value is available."
            ),
            classification="ORACLE_MISSING",
        )

    # Compare at the precision Power BI displays (only when declared).
    decimals = _display_decimals(metric)
    cmp_spotfire = _quantize(spotfire_value, decimals) if has_spotfire else None
    cmp_oracle = _quantize(oracle_value, decimals) if oracle_approved else None

    if has_spotfire:
        result = _compare_three_way(
            cmp_spotfire,
            actual_value,
            cmp_oracle,
            abs_tol=metric.get("absolute_tolerance"),
            rel_tol_pct=metric.get("tolerance_pct"),
            oracle_approved=oracle_approved,
        )
    else:
        # No Spotfire value (e.g. the source expression could not be
        # evaluated). The oracle must NOT be used as a stand-in for the
        # source: that would make "source == oracle" true by construction
        # and let the metric PASS without any Spotfire evidence. Check the
        # target against the oracle, then cap a would-be PASS.
        result = _compare_three_way(
            cmp_oracle,
            actual_value,
            cmp_oracle,
            abs_tol=metric.get("absolute_tolerance"),
            rel_tol_pct=metric.get("tolerance_pct"),
            oracle_approved=True,
        )
        if result["status"] == "PASS":
            result = {
                **result,
                "status": "INCONCLUSIVE",
                "classification": "SOURCE_VALUE_MISSING",
                "reason": (
                    "Power BI matches the approved oracle, but no Spotfire "
                    "value was available, so the three-way check is "
                    "incomplete and cannot pass."
                ),
            }
        elif result["status"] == "FAIL":
            result = {
                **result,
                "classification": "TARGET_ORACLE_MISMATCH",
                "reason": (
                    "Power BI differs from the approved oracle "
                    "(no Spotfire value was available)."
                ),
            }

    status = result["status"]
    reason = result["reason"]

    notes: List[str] = []
    if oracle_value is not None and not oracle_approved:
        notes.append(
            "An oracle value exists but has no approval_ref, so it was "
            "not treated as approved."
        )
    if not has_spotfire:
        notes.append("No Spotfire value was supplied.")
    if decimals is not None:
        notes.append(
            f"Spotfire/oracle values were rounded half-up to the "
            f"{decimals} decimal(s) Power BI displays before comparing."
        )
    if result.get("tolerance_source") == "DEFAULT_UNAPPROVED":
        notes.append("No tolerance was defined for this metric.")

    # Values for the reader.
    reason = (
        f"{reason} Spotfire: {_s(spotfire_value)}, "
        f"Power BI: {_s(actual_value)}, Oracle: {_s(oracle_value)}."
    )
    if notes:
        reason = f"{reason} {' '.join(notes)}"

    return _metric_row(
        step_number, metric,
        powerbi_value=actual_value,
        status=status,
        reason=reason,
        classification=result["classification"],
        extra={
            "absolute_diff": str(result["absoluteDiff"]),
            "relative_diff_pct": str(result["relativeDiffPct"]),
            "tolerance_pct": _s(metric.get("tolerance_pct")),
            "absolute_tolerance": _s(metric.get("absolute_tolerance")),
            "tolerance_source": result.get("tolerance_source"),
            "comparison_mode": result.get("mode"),
            "oracle_approved": oracle_approved,
            "approval_ref": approval_ref,
            "display_decimals": decimals,
        },
    )


# ============================================================================
# Journey comparison
# ============================================================================

def _step_evidence(actual: Optional[Dict[str, Any]]) -> List[Any]:
    if not actual:
        return []
    evidence = list(actual.get("evidence") or [])
    if actual.get("screenshot"):
        evidence.append(actual["screenshot"])
    return evidence


def _step_duration(actual: Optional[Dict[str, Any]]) -> Any:
    if not actual:
        return None
    return actual.get("duration_ms", actual.get("timing_ms"))


def compare_journey_steps(
    expected_steps: List[Dict[str, Any]],
    target_steps: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """
    A step PASSES only when behavior == PASS and every metric == PASS.
    If a step FAILS or is BLOCKED, later steps become BLOCKED.
    """

    expected_by_step = {s["step_number"]: s for s in expected_steps}
    target_by_step = {s["step_number"]: s for s in target_steps}

    step_numbers = sorted(set(expected_by_step) | set(target_by_step))

    results: List[Dict[str, Any]] = []
    journey_broken = False
    broken_at = None

    for step_number in step_numbers:
        expected = expected_by_step.get(step_number)
        actual = target_by_step.get(step_number)
        base = expected or actual

        role = (
            (actual or {}).get("role")
            or (expected or {}).get("role")
            or "unspecified"
        )

        def _header() -> Dict[str, Any]:
            return {
                "step_number": step_number,
                "action_type": base.get("action_type"),
                "requested_action": base.get("requested_action"),
                "role": role,
            }

        # ------------------------------------------------------------------
        # CASCADE
        # ------------------------------------------------------------------
        if journey_broken:
            cascade_reason = (
                f"Not evaluated because step {broken_at} failed or was blocked."
            )
            results.append({
                **_header(),
                "status": "BLOCKED",
                "behavior": {
                    "status": "BLOCKED",
                    "expected_state": (expected or {}).get(
                        "expected_state", (expected or {}).get("observed_state")
                    ),
                    "actual_state": None,
                    "reason": cascade_reason,
                },
                "metrics": _blocked_metrics(expected, step_number, cascade_reason),
                "evidence": _step_evidence(actual),
                "duration_ms": _step_duration(actual),
                "reason": f"Journey stopped after step {broken_at}.",
            })
            continue

        # ------------------------------------------------------------------
        # MISSING STEP
        # ------------------------------------------------------------------
        if expected is None or actual is None:
            journey_broken = True
            broken_at = step_number
            missing_reason = "Step is missing on one side (expected vs actual)."

            results.append({
                **_header(),
                "status": "BLOCKED",
                "behavior": {"status": "BLOCKED", "reason": missing_reason},
                "metrics": _blocked_metrics(expected, step_number, missing_reason),
                "evidence": [],
                "duration_ms": None,
                "reason": "Cannot compare missing journey step.",
            })
            continue

        # ------------------------------------------------------------------
        # ACCESS DENIED
        # ------------------------------------------------------------------
        if actual.get("access_denied"):
            journey_broken = True
            broken_at = step_number

            results.append({
                **_header(),
                "status": "BLOCKED",
                "behavior": {"status": "BLOCKED", "reason": "Access denied."},
                "metrics": _blocked_metrics(
                    expected, step_number, "Power BI access was denied."
                ),
                "evidence": _step_evidence(actual),
                "duration_ms": _step_duration(actual),
                "reason": "Power BI access was denied.",
            })
            continue

        # ------------------------------------------------------------------
        # BEHAVIOR CHECK
        # ------------------------------------------------------------------
        expected_state = expected.get(
            "expected_state", expected.get("observed_state")
        )
        actual_state = actual.get("observed_state")

        execution = actual.get("execution") or {}
        state_capture = actual.get("state_capture") or {}

        if actual.get("capture_error"):
            behavior_status = "BLOCKED"
            behavior_reason = actual["capture_error"]

        elif execution.get("executed") is False:
            behavior_status = "BLOCKED"
            behavior_reason = f"Action failed to execute: {execution.get('error')}"

        elif actual_state is None:
            behavior_status = "BLOCKED"
            behavior_reason = (
                "Power BI state could not be captured."
                + (
                    f" ({state_capture.get('error')})"
                    if state_capture.get("error")
                    else ""
                )
            )

        elif _behavior_matches(
            expected_state, actual_state, expected.get("state_match", "exact")
        ):
            behavior_status = "PASS"
            behavior_reason = (
                f"Expected state '{expected_state}' matches observed "
                f"Power BI state '{actual_state}'."
            )

        else:
            behavior_status = "FAIL"
            behavior_reason = (
                f"Expected state '{expected_state}' does not match observed "
                f"Power BI state '{actual_state}'."
            )

        # ------------------------------------------------------------------
        # METRIC CHECKS
        # ------------------------------------------------------------------
        actual_metric_map = {
            m["metric_id"]: m
            for m in actual.get("metrics", [])
            if "metric_id" in m
        }

        metric_results: List[Dict[str, Any]] = []

        for expected_metric in expected.get("metrics", []):
            metric_id = expected_metric["metric_id"]
            actual_metric = actual_metric_map.get(metric_id)

            if actual_metric is None:
                metric_results.append(
                    _metric_row(
                        step_number, expected_metric,
                        powerbi_value=None,
                        status="BLOCKED",
                        reason="Power BI target value was not captured.",
                    )
                )
                continue

            if actual_metric.get("capture_error"):
                metric_results.append(
                    _metric_row(
                        step_number, expected_metric,
                        powerbi_value=None,
                        status="BLOCKED",
                        reason=(
                            "Power BI metric could not be captured: "
                            f"{actual_metric['capture_error']}"
                        ),
                    )
                )
                continue

            metric_results.append(
                compare_metric(
                    step_number=step_number,
                    metric=expected_metric,
                    actual_value=actual_metric.get("value"),
                )
            )

        # ------------------------------------------------------------------
        # STEP STATUS ROLL-UP
        # ------------------------------------------------------------------
        metric_statuses = [m.get("status") for m in metric_results]

        if behavior_status == "BLOCKED":
            step_status = "BLOCKED"
            reason = behavior_reason

        elif behavior_status == "FAIL":
            step_status = "FAIL"
            reason = behavior_reason

        elif "FAIL" in metric_statuses:
            step_status = "FAIL"
            failed = next(m for m in metric_results if m.get("status") == "FAIL")
            reason = (
                f"Metric '{failed.get('metric_name')}' failed. "
                f"{failed.get('reason')}"
            )

        elif "BLOCKED" in metric_statuses:
            step_status = "BLOCKED"
            blocked = next(m for m in metric_results if m.get("status") == "BLOCKED")
            reason = (
                f"Metric '{blocked.get('metric_name')}' was blocked. "
                f"{blocked.get('reason')}"
            )

        elif "INCONCLUSIVE" in metric_statuses or "SKIPPED" in metric_statuses:
            step_status = "INCONCLUSIVE"
            reason = "One or more KPI assertions are inconclusive and require review."

        else:
            step_status = "PASS"
            reason = (
                "Behavior and KPI assertions passed."
                if metric_results
                else "Behavior check passed."
            )

        # INCONCLUSIVE does not stop the journey (later steps can still run);
        # FAIL / BLOCKED do.
        if step_status in {"FAIL", "BLOCKED"}:
            journey_broken = True
            broken_at = step_number

        results.append({
            **_header(),
            "status": step_status,
            "behavior": {
                "status": behavior_status,
                "expected_state": expected_state,
                "actual_state": actual_state,
                "reason": behavior_reason,
            },
            "metrics": metric_results,
            "evidence": _step_evidence(actual),
            "duration_ms": _step_duration(actual),
            "reason": reason,
        })

    return results


# ============================================================================
# Summary
# ============================================================================

def summarize_journey(step_results: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Journey-level counts. Roll-up: FAIL > BLOCKED > INCONCLUSIVE > PASS."""

    total = len(step_results)
    passed = sum(1 for r in step_results if r["status"] == "PASS")
    failed = sum(1 for r in step_results if r["status"] == "FAIL")
    blocked = sum(1 for r in step_results if r["status"] == "BLOCKED")
    inconclusive = sum(1 for r in step_results if r["status"] == "INCONCLUSIVE")

    if failed > 0:
        overall_status = "FAIL"
    elif blocked > 0:
        overall_status = "BLOCKED"
    elif inconclusive > 0:
        overall_status = "INCONCLUSIVE"
    elif total > 0 and passed == total:
        overall_status = "PASS"
    else:
        overall_status = "INCONCLUSIVE"

    return {
        "total_steps": total,
        "passed_steps": passed,
        "failed_steps": failed,
        "blocked_steps": blocked,
        "inconclusive_steps": inconclusive,
        "status": overall_status,
    }