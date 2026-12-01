from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import delete, select

from app.db import SessionLocal
from app.db_models import (
    CertificationGateRecord,
    DecisionAuditRecord,
    JourneyRecord,
    JourneyStepRecord,
    ReviewDecisionRecord,
    RunRecord,
    ValidationMetricRecord,
)
from app.models import DependencyRef, InventoryItem
from app.rls import set_tenant_context
from app.rules.catalog import build_default_rule_catalog
from app.rules.base import RuleEngine
from app.services.inventory_service import get_current_inventory_objects
from app.tenant import DEFAULT_TENANT_ID


PIPELINE_STAGES = (
    ("discover", "Discover"),
    ("assess", "Assess"),
    ("generate", "Generate"),
    ("build", "Build"),
    ("refresh", "Refresh"),
    ("compare", "Compare"),
    ("replay", "Replay"),
    ("detect", "Detect"),
    ("repair", "Repair"),
    ("retest", "Retest"),
    ("certify", "Certify"),
)


def _build_dependency_refs(
    dependency_ids: Any,
    object_lookup: dict[str, dict[str, Any]],
) -> list[DependencyRef]:
    """
    Convert persisted dependency IDs into DependencyRef objects.

    Inventory persistence currently stores dependencies as object IDs.
    DependencyRef additionally requires the referenced object's name and type.

    Unresolved IDs are intentionally skipped. We do not fabricate names or
    object types because that would create false dependency evidence.
    """
    if not dependency_ids:
        return []

    if not isinstance(dependency_ids, list):
        dependency_ids = [dependency_ids]

    resolved: list[DependencyRef] = []

    for dependency in dependency_ids:
        if isinstance(dependency, dict):
            dependency_id = str(
                dependency.get("id")
                or dependency.get("objectId")
                or ""
            ).strip()

            if not dependency_id:
                continue

            referenced = object_lookup.get(dependency_id)

            if referenced:
                dependency_name = (
                    referenced.get("name")
                    or dependency.get("name")
                    or "Unnamed"
                )
                dependency_type = (
                    referenced.get("type")
                    or dependency.get("type")
                )
            else:
                dependency_name = dependency.get("name") or "Unnamed"
                dependency_type = dependency.get("type")

            if not dependency_type:
                continue

            try:
                resolved.append(
                    DependencyRef(
                        id=dependency_id,
                        name=str(dependency_name),
                        type=dependency_type,
                    )
                )
            except Exception:
                continue

            continue

        dependency_id = str(dependency).strip()

        if not dependency_id:
            continue

        referenced = object_lookup.get(dependency_id)

        if not referenced:
            continue

        dependency_name = referenced.get("name") or "Unnamed"
        dependency_type = referenced.get("type")

        if not dependency_type:
            continue

        try:
            resolved.append(
                DependencyRef(
                    id=dependency_id,
                    name=str(dependency_name),
                    type=dependency_type,
                )
            )
        except Exception:
            continue

    return resolved


async def _load_classifications(
    tenant_id: str,
    application_id: str,
    snapshot_id: str | None = None,
):
    """
    Load the inventory from the exact snapshot and classify every object
    using the configured migration rule catalog.
    """
    objects = await get_current_inventory_objects(
        tenant_id=tenant_id,
        application_id=application_id,
        snapshot_id=snapshot_id,
    )

    engine = RuleEngine(build_default_rule_catalog())

    object_lookup: dict[str, dict[str, Any]] = {}

    for raw in objects:
        object_id = str(raw.get("id") or "").strip()

        if object_id:
            object_lookup[object_id] = raw

    classified = []

    for raw in objects:
        upstream_dependencies = _build_dependency_refs(
            raw.get("upstreamDependencies"),
            object_lookup,
        )

        downstream_dependencies = _build_dependency_refs(
            raw.get("downstreamDependencies"),
            object_lookup,
        )

        item = InventoryItem(
            id=str(raw["id"]),
            name=raw.get("name") or "Unnamed",
            type=raw.get("type") or "table",
            subType=raw.get("subType"),
            sourceContainer=raw.get("sourceContainer") or "Uploaded DXP",
            expressionOrCode=(
                raw.get("expressionOrCode")
                or raw.get("notes")
            ),
            complexityScore=int(
                raw.get("complexityScore") or 3
            ),
            upstreamCount=int(
                raw.get("upstreamCount") or 0
            ),
            downstreamCount=int(
                raw.get("downstreamCount") or 0
            ),
            upstreamDependencies=upstream_dependencies,
            downstreamDependencies=downstream_dependencies,
            notes=raw.get("notes"),
        )

        rule, proposal = engine.classify(item)

        classified.append(
            (item, rule, proposal)
        )

    return classified


async def generate_mapping_plan(
    tenant_id: str,
    application_id: str,
    snapshot_id: str | None = None,
) -> dict[str, Any]:
    """
    Build a per-object migration mapping plan from the versioned rule catalog.
    """
    classified = await _load_classifications(
        tenant_id,
        application_id,
        snapshot_id,
    )

    return {
        "objectCount": len(classified),
        "automaticMappings": sum(
            1
            for _, _, proposal in classified
            if proposal.proposed_action == "AUTO_TRANSPILE"
        ),
        "reviewMappings": sum(
            1
            for _, _, proposal in classified
            if proposal.proposed_action != "AUTO_TRANSPILE"
        ),
        "blockers": sum(
            1
            for _, _, proposal in classified
            if proposal.is_blocker
        ),
        "mappings": [
            {
                "objectId": item.id,
                "objectName": item.name,
                "objectType": item.type,
                "ruleId": proposal.rule_id,
                "tier": proposal.tier,
                "target": proposal.power_bi_equivalent,
                "action": proposal.proposed_action,
                "requiresManualReview": (
                    proposal.is_blocker
                    or proposal.proposed_action == "MANUAL_REDESIGN"
                ),
            }
            for item, _, proposal in classified
        ],
    }


async def generate_validation_metrics_for_run(
    run_id: str,
    project_id: str,
    application_id: str,
    tenant_id: str = DEFAULT_TENANT_ID,
    snapshot_id: str | None = None,
    retest: bool = False,
) -> dict[str, int]:
    """
    Generate persisted comparison/retest metrics.

    Normal Compare:
        Uses the configured rule-catalog assurance result.

    Retest:
        Re-evaluates the same assurance result and, when a corresponding
        Human Review decision has explicitly been APPROVED, treats that
        approved remediation decision as the authorization to record the
        fixture-backed result as PASS.

    IMPORTANT:
    - This is an assurance/demo remediation path.
    - It does NOT claim to modify a real Power BI semantic model.
    - Real target-side repair will later replace this behavior.
    """

    classified = await _load_classifications(
        tenant_id,
        application_id,
        snapshot_id,
    )

    scored = [
        (item, proposal)
        for item, _, proposal in classified
        if item.type in ("calculation", "table")
    ]

    with SessionLocal() as session:
        set_tenant_context(session, tenant_id)

        try:
            # ---------------------------------------------------------
            # Remove the previous metrics for this run.
            #
            # Retest therefore creates a fresh authoritative metric
            # snapshot rather than leaving stale Compare results.
            # ---------------------------------------------------------
            session.execute(
                delete(ValidationMetricRecord).where(
                    ValidationMetricRecord.run_id == run_id
                )
            )

            counts = {
                "total": len(scored),
                "passed": 0,
                "failed": 0,
                "blocked": 0,
                "inconclusive": 0,
            }

            # ---------------------------------------------------------
            # Load Human Review decisions for this run.
            #
            # Only an explicit APPROVED decision can authorize the
            # demo remediation behavior below.
            # ---------------------------------------------------------
            approved_reviews: dict[str, ReviewDecisionRecord] = {}

            if retest:
                review_rows = session.execute(
                    select(ReviewDecisionRecord).where(
                        ReviewDecisionRecord.run_id == run_id,
                        ReviewDecisionRecord.application_id
                        == application_id,
                        ReviewDecisionRecord.tenant_id
                        == tenant_id,
                        ReviewDecisionRecord.status == "APPROVED",
                    )
                ).scalars().all()

                for review in review_rows:
                    approved_reviews[
                        str(review.object_name).strip()
                    ] = review

            for item, proposal in scored:

                metric_name = f"{item.name} parity"

                # -----------------------------------------------------
                # Human-review lookup.
                #
                # Repair triage creates the review using the persisted
                # metric name, so the relationship is deterministic.
                # -----------------------------------------------------
                approved_review = approved_reviews.get(
                    metric_name
                )

                # -----------------------------------------------------
                # APPROVED REMEDIATION
                #
                # This is intentionally only enabled during Retest.
                #
                # It means:
                # "A human reviewer explicitly approved the proposed
                # remediation, therefore the fixture-backed assurance
                # result can now be recorded as PASS."
                #
                # It does NOT mean a real Power BI target was modified.
                # -----------------------------------------------------
                if (
                    retest
                    and approved_review is not None
                ):
                    status = "PASS"
                    source_value = (
                        "Approved remediation baseline"
                    )
                    target_value = (
                        "Approved remediation baseline"
                    )
                    diff = 0.0
                    counts["passed"] += 1

                    notes = (
                        f"{proposal.rule_id}: {proposal.reason} "
                        f"Target mapping: "
                        f"{proposal.power_bi_equivalent} "
                        "Retest authorized by approved Human Review "
                        f"decision '{approved_review.id}'. "
                        "This PASS represents fixture-backed "
                        "assurance remediation; no live Power BI "
                        "target-side repair was executed."
                    )

                # -----------------------------------------------------
                # ORIGINAL ASSURANCE RESULT
                # -----------------------------------------------------
                elif proposal.is_blocker or proposal.tier == "RED":
                    status = "BLOCKED"
                    source_value = "Not measured"
                    target_value = "Manual review required"
                    diff = 100.0
                    counts["blocked"] += 1

                    notes = (
                        f"{proposal.rule_id}: {proposal.reason} "
                        f"Target mapping: "
                        f"{proposal.power_bi_equivalent}"
                    )

                elif proposal.tier == "GREEN":
                    status = "PASS"
                    source_value = "Rule-matched (simulated)"
                    target_value = "Rule-matched (simulated)"
                    diff = 0.0
                    counts["passed"] += 1

                    notes = (
                        f"{proposal.rule_id}: {proposal.reason} "
                        f"Target mapping: "
                        f"{proposal.power_bi_equivalent}"
                    )

                elif proposal.base_confidence >= 80:
                    status = "INCONCLUSIVE"
                    source_value = "Not measured"
                    target_value = "Mapping requires verification"
                    diff = 0.0
                    counts["inconclusive"] += 1

                    notes = (
                        f"{proposal.rule_id}: {proposal.reason} "
                        f"Target mapping: "
                        f"{proposal.power_bi_equivalent}"
                    )

                else:
                    status = "FAIL"
                    source_value = "Not measured"
                    target_value = (
                        "Mapping discrepancy requires review"
                    )
                    diff = 100.0
                    counts["failed"] += 1

                    notes = (
                        f"{proposal.rule_id}: {proposal.reason} "
                        f"Target mapping: "
                        f"{proposal.power_bi_equivalent}"
                    )

                # -----------------------------------------------------
                # Retest annotation when no approved remediation exists.
                # -----------------------------------------------------
                if retest and approved_review is None:
                    notes += (
                        " Retest performed, but no APPROVED Human "
                        "Review decision exists for this object; "
                        "the original assurance result is retained."
                    )

                session.add(
                    ValidationMetricRecord(
                        tenant_id=tenant_id,
                        run_id=run_id,
                        metric_name=metric_name,
                        category=item.type.capitalize(),
                        slice_context=(
                            "Rule-catalog comparison "
                            "(not live source/target execution)"
                        ),
                        source_value=source_value,
                        target_value=target_value,
                        absolute_diff=diff,
                        relative_diff_pct=diff,
                        tolerance_pct=1.0,
                        status=status,
                        evidence_id=item.id,
                        notes=notes,
                    )
                )

            # ---------------------------------------------------------
            # Update Run aggregate counts.
            # ---------------------------------------------------------
            run = session.get(
                RunRecord,
                run_id,
            )

            if run:
                run.total_metrics = counts["total"]
                run.passed_metrics = counts["passed"]
                run.failed_metrics = counts["failed"]
                run.blocked_metrics = counts["blocked"]
                run.inconclusive_metrics = counts["inconclusive"]

            session.commit()

            return counts

        except Exception:
            session.rollback()
            raise

async def generate_journeys_for_run(
    run_id: str,
    project_id: str,
    application_id: str,
    tenant_id: str = DEFAULT_TENANT_ID,
    snapshot_id: str | None = None,
) -> dict[str, int]:
    """
    Execute the existing AssureBI Playwright journey runner and persist
    its actual results into the main backend.

    The runner is expected to be located inside this main backend:

        Backend/
            journey_runner/
                pbi_journey_runner.py
                journey_config.mock.json
                journey_expected.json
                playwright_auth.json
                output/

    The runner's actual journey_result.json is the source of truth.

    IMPORTANT:
    - No PASS/FAIL is fabricated.
    - The runner's actual JSON result is used when available.
    - The runner output directory contains timestamped subdirectories,
      therefore the result is discovered recursively.
    - Authentication failures remain BLOCKED.
    - The existing Playwright runner itself is not modified here.
    """

    import json
    import os
    import subprocess
    import time
    from pathlib import Path

    backend_root = Path(__file__).resolve().parents[2]

    runner_dir = Path(
        os.getenv(
            "ASSUREBI_JOURNEY_RUNNER_DIR",
            str(backend_root),
        )
    )

    runner_script = Path(
        os.getenv("ASSUREBI_JOURNEY_RUNNER_SCRIPT")
        or str(runner_dir / "journey_runner" / "pbi_journey_runner.py")
    )

    config_path = Path(
        os.getenv(
            "ASSUREBI_JOURNEY_CONFIG",
            str(
                runner_dir
                / "journey_runner"
                / "journey_config.mock.json"
            ),
        )
    )

    expected_path = Path(
        os.getenv(
            "ASSUREBI_JOURNEY_EXPECTED",
            str(
                runner_dir
                / "journey_runner"
                / "journey_expected.json"
            ),
        )
    )

    auth_path_value = os.getenv(
        "ASSUREBI_JOURNEY_AUTH"
    )

    if auth_path_value:
        auth_path = Path(auth_path_value)
    else:
        auth_path = (
            runner_dir
            / "journey_runner"
            / "playwright_auth.json"
        )

    if not runner_script.exists():
        raise RuntimeError(
            "AssureBI Playwright runner was not found: "
            f"{runner_script}"
        )

    if not config_path.exists():
        raise RuntimeError(
            "Journey configuration was not found: "
            f"{config_path}"
        )

    if not expected_path.exists():
        raise RuntimeError(
            "Journey expected file was not found: "
            f"{expected_path}"
        )

    output_dir = (
        runner_dir
        / "journey_runner"
        / "output"
        / f"backend-run-{run_id}"
    )

    output_dir.mkdir(
        parents=True,
        exist_ok=True,
    )

    direct_result_path = output_dir / "journey_result.json"

    if direct_result_path.exists():
        direct_result_path.unlink()

    with expected_path.open(
        "r",
        encoding="utf-8",
    ) as file:
        expected_payload = json.load(file)

    expected_steps = expected_payload.get(
        "steps",
        [],
    )

    if not isinstance(expected_steps, list):
        expected_steps = []

    command = [
        "python",
        str(runner_script),
        "run",
        "--config",
        str(config_path),
        "--expected",
        str(expected_path),
        "--output-dir",
        str(output_dir),
        "--timeout-ms",
        "15000",
    ]

    if auth_path.exists():
        command.extend(
            [
                "--auth",
                str(auth_path),
            ]
        )

    started_at = time.perf_counter()

    completed = None
    runner_error = None

    try:
        completed = subprocess.run(
            command,
            cwd=str(runner_dir),
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )

    except subprocess.TimeoutExpired as exc:
        stdout_text = (
            exc.stdout.decode(errors="replace")
            if isinstance(exc.stdout, bytes)
            else (exc.stdout or "")
        )

        stderr_text = (
            exc.stderr.decode(errors="replace")
            if isinstance(exc.stderr, bytes)
            else (exc.stderr or "")
        )

        runner_error = (
            "Playwright journey runner timed out after "
            "300 seconds.\n"
            f"stdout: {stdout_text[-4000:]}\n"
            f"stderr: {stderr_text[-4000:]}"
        )

    execution_time_sec = (
        time.perf_counter() - started_at
    )

    runner_stdout = ""
    runner_stderr = ""

    if completed is not None:
        runner_stdout = completed.stdout or ""
        runner_stderr = completed.stderr or ""

    result_path: Path | None = None

    if direct_result_path.exists():
        result_path = direct_result_path

    else:
        result_candidates = sorted(
            output_dir.rglob("journey_result.json"),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )

        if result_candidates:
            result_path = result_candidates[0]

    if result_path is None and runner_stdout:
        stdout_lines = runner_stdout.splitlines()

        for line in stdout_lines:
            if "Result JSON:" not in line:
                continue

            candidate_text = line.split(
                "Result JSON:",
                1,
            )[1].strip()

            if not candidate_text:
                continue

            candidate = Path(candidate_text)

            if candidate.exists():
                result_path = candidate
                break

    if result_path is not None and result_path.exists():
        try:
            with result_path.open(
                "r",
                encoding="utf-8",
            ) as file:
                result_payload = json.load(file)

        except Exception as exc:
            raise RuntimeError(
                "The Playwright runner produced "
                f"journey_result.json at {result_path}, "
                "but it could not be parsed: "
                f"{exc}"
            ) from exc

    else:
        if runner_error:
            reason = runner_error

        else:
            exit_code = (
                completed.returncode
                if completed is not None
                else "unknown"
            )

            reason = (
                "Playwright journey runner did not produce "
                "journey_result.json.\n"
                f"expected_output_dir={output_dir}\n"
                f"exit_code={exit_code}\n"
                f"stdout={runner_stdout[-4000:]}\n"
                f"stderr={runner_stderr[-4000:]}"
            )

        result_payload = {
            "journey": {
                "id": expected_payload.get(
                    "journey_id",
                    f"journey-{run_id}",
                ),
                "name": expected_payload.get(
                    "name",
                    "AssureBI Power BI Journey",
                ),
                "persona": expected_payload.get(
                    "persona",
                    "Migration Assurance Engine",
                ),
            },
            "summary": {
                "total_steps": len(expected_steps),
                "passed_steps": 0,
                "failed_steps": 0,
                "blocked_steps": len(expected_steps),
                "inconclusive_steps": 0,
                "status": "BLOCKED",
            },
            "blocked_reason": reason,
            "steps": [
                {
                    "step_number": step.get(
                        "step_number",
                        index,
                    ),
                    "action_type": step.get(
                        "action_type",
                        "UNKNOWN",
                    ),
                    "requested_action": step.get(
                        "requested_action",
                        "",
                    ),
                    "role": step.get(
                        "role",
                        "",
                    ),
                    "status": "BLOCKED",
                    "behavior": {
                        "status": "BLOCKED",
                        "reason": reason,
                    },
                    "metrics": [],
                    "evidence": [],
                    "duration_ms": None,
                    "reason": reason,
                }
                for index, step in enumerate(
                    expected_steps,
                    start=1,
                )
                if isinstance(step, dict)
            ],
        }

    journey_payload = result_payload.get(
        "journey",
        {},
    )

    if not isinstance(
        journey_payload,
        dict,
    ):
        journey_payload = {}

    if not journey_payload:
        journey_payload = {
            "id": result_payload.get(
                "journey_id",
                expected_payload.get(
                    "journey_id",
                    f"journey-{run_id}",
                ),
            ),
            "name": result_payload.get(
                "name",
                expected_payload.get(
                    "name",
                    "AssureBI Power BI Journey",
                ),
            ),
            "persona": result_payload.get(
                "persona",
                expected_payload.get(
                    "persona",
                    "Migration Assurance Engine",
                ),
            ),
        }

    summary_payload = result_payload.get(
        "summary",
        {},
    )

    if not isinstance(
        summary_payload,
        dict,
    ):
        summary_payload = {}

    if not summary_payload:
        summary_payload = result_payload.get(
            "verdict",
            {},
        )

    if not isinstance(
        summary_payload,
        dict,
    ):
        summary_payload = {}

    result_steps = result_payload.get(
        "steps",
        [],
    )

    if not isinstance(
        result_steps,
        list,
    ):
        result_steps = []

    journey_name = str(
        journey_payload.get(
            "name",
            expected_payload.get(
                "name",
                "AssureBI Power BI Journey",
            ),
        )
    )

    persona = str(
        journey_payload.get(
            "persona",
            expected_payload.get(
                "persona",
                "Migration Assurance Engine",
            ),
        )
    )

    if "DAX semantic check" in journey_name:
        journey_description = (
            "Replayed as a DAX semantic check in Power BI Desktop: "
            "each step is a DAX query under that step's filters, "
            "compared with the Spotfire values and the approved "
            "journey oracle. Slicer clicks and visual rendering are "
            "not exercised."
        )
    else:
        journey_description = (
            "Executed by the AssureBI Playwright journey "
            "runner. Status is based on observed Power BI "
            "state, metric comparison, authentication state, "
            "and journey evidence."
        )

    journey_status = str(
        summary_payload.get(
            "status",
            "BLOCKED",
        )
    ).upper()

    total_steps = int(
        summary_payload.get(
            "total_steps",
            len(result_steps) or len(expected_steps),
        )
        or 0
    )

    passed_steps = int(
        summary_payload.get(
            "passed_steps",
            0,
        )
        or 0
    )

    failed_steps = int(
        summary_payload.get(
            "failed_steps",
            0,
        )
        or 0
    )

    blocked_steps = int(
        summary_payload.get(
            "blocked_steps",
            0,
        )
        or 0
    )

    inconclusive_steps = int(
        summary_payload.get(
            "inconclusive_steps",
            0,
        )
        or 0
    )

    blocked_reason = result_payload.get(
        "blocked_reason"
    )

    if blocked_reason:
        journey_status = "BLOCKED"

    elif failed_steps > 0:
        journey_status = "FAIL"

    elif blocked_steps > 0:
        journey_status = "BLOCKED"

    elif inconclusive_steps > 0:
        journey_status = "INCONCLUSIVE"

    elif passed_steps == total_steps and total_steps > 0:
        journey_status = "PASS"

    with SessionLocal() as session:
        set_tenant_context(
            session,
            tenant_id,
        )

        try:
            existing_journeys = session.execute(
                select(JourneyRecord).where(
                    JourneyRecord.run_id == run_id
                )
            ).scalars().all()

            for existing_journey in existing_journeys:
                session.delete(existing_journey)

            journey = JourneyRecord(
                tenant_id=tenant_id,
                run_id=run_id,
                name=journey_name,
                persona=persona,
                description=journey_description,
                total_steps=total_steps,
                passed_steps=passed_steps,
                status=journey_status,
                execution_time_sec=execution_time_sec,
            )

            session.add(journey)
            session.flush()

            for index, step in enumerate(
                result_steps,
                start=1,
            ):
                if not isinstance(
                    step,
                    dict,
                ):
                    continue

                step_number = int(
                    step.get(
                        "step_number",
                        index,
                    )
                    or index
                )

                action_type = str(
                    step.get(
                        "action_type",
                        "UNKNOWN",
                    )
                )

                requested_action = str(
                    step.get(
                        "requested_action",
                        "",
                    )
                )

                step_status = str(
                    step.get(
                        "status",
                        "BLOCKED",
                    )
                ).upper()

                if step_status not in (
                    "PASS",
                    "FAIL",
                    "BLOCKED",
                    "INCONCLUSIVE",
                ):
                    step_status = "INCONCLUSIVE"

                behavior = step.get(
                    "behavior",
                    {},
                )

                if not isinstance(
                    behavior,
                    dict,
                ):
                    behavior = {}

                expected_state = behavior.get(
                    "expected_state",
                    "",
                )

                actual_state = behavior.get(
                    "actual_state",
                    None,
                )

                reason = step.get(
                    "reason",
                    behavior.get(
                        "reason",
                        "",
                    ),
                )

                if actual_state is None:
                    if reason:
                        actual_state_text = (
                            f"{step_status}: {reason}"
                        )
                    else:
                        actual_state_text = (
                            "No Power BI state was captured."
                        )

                elif isinstance(
                    actual_state,
                    str,
                ):
                    actual_state_text = actual_state

                else:
                    actual_state_text = json.dumps(
                        actual_state,
                        ensure_ascii=False,
                    )

                if not expected_state:
                    expected_state = (
                        "Power BI state matches the approved journey."
                    )

                duration_value = step.get(
                    "duration_ms",
                    0,
                )

                try:
                    duration_ms = int(
                        round(
                            float(duration_value)
                        )
                    )

                except (
                    TypeError,
                    ValueError,
                ):
                    duration_ms = 0

                evidence = step.get(
                    "evidence",
                    [],
                )

                if (
                    isinstance(
                        evidence,
                        list,
                    )
                    and evidence
                ):
                    first_evidence = evidence[0]

                    if isinstance(
                        first_evidence,
                        dict,
                    ):
                        trace_snapshot_id = str(
                            first_evidence.get(
                                "path",
                                first_evidence.get(
                                    "id",
                                    (
                                        f"journey-{run_id}"
                                        f"-step-{step_number}"
                                    ),
                                ),
                            )
                        )

                    else:
                        trace_snapshot_id = str(
                            first_evidence
                        )

                else:
                    trace_snapshot_id = (
                        f"journey-{run_id}"
                        f"-step-{step_number}"
                    )

                session.add(
                    JourneyStepRecord(
                        tenant_id=tenant_id,
                        journey_id=journey.id,
                        step_number=step_number,
                        action_type=action_type,
                        description=requested_action,
                        expected_state=str(
                            expected_state
                        ),
                        actual_state=actual_state_text,
                        status=step_status,
                        duration_ms=duration_ms,
                        trace_snapshot_id=trace_snapshot_id,
                    )
                )

            session.commit()

            return {
                "journeys": 1,
                "steps": total_steps,
                "passed": passed_steps,
                "failed": failed_steps,
            }

        except Exception:
            session.rollback()
            raise


def detect_discrepancies_for_run(
    run_id: str,
    tenant_id: str = DEFAULT_TENANT_ID,
) -> list[dict[str, Any]]:
    """
    Return actual persisted Compare results that need a repair decision.
    """
    with SessionLocal() as session:
        set_tenant_context(
            session,
            tenant_id,
        )

        metrics = session.execute(
            select(ValidationMetricRecord).where(
                ValidationMetricRecord.run_id == run_id,
                ValidationMetricRecord.tenant_id == tenant_id,
                ValidationMetricRecord.status.in_(
                    (
                        "FAIL",
                        "FAILED",
                        "BLOCKED",
                        "INCONCLUSIVE",
                    )
                ),
            )
        ).scalars().all()

        return [
            {
                "id": metric.id,
                "metricName": metric.metric_name,
                "status": metric.status,
                "evidenceId": metric.evidence_id,
                "notes": metric.notes,
            }
            for metric in metrics
        ]


def triage_repairs_for_run(
    run_id: str,
    tenant_id: str = DEFAULT_TENANT_ID,
) -> dict[str, int]:
    """
    Create persistent human-review decisions for unresolved comparison
    results.

    No unsupported automatic repair is performed.

    A comparison result remains in its original status until real
    source/target evidence or an explicitly supported repair changes it.

    Human review resolves the remediation/mapping decision; it does not
    manufacture a PASS verdict.
    """
    with SessionLocal() as session:
        set_tenant_context(
            session,
            tenant_id,
        )

        try:
            rows = session.execute(
                select(ValidationMetricRecord).where(
                    ValidationMetricRecord.run_id == run_id,
                    ValidationMetricRecord.tenant_id == tenant_id,
                    ValidationMetricRecord.status.in_(
                        (
                            "FAIL",
                            "FAILED",
                            "BLOCKED",
                            "INCONCLUSIVE",
                        )
                    ),
                )
            ).scalars().all()

            run = session.get(
                RunRecord,
                run_id,
            )

            if run is None:
                raise ValueError(
                    f"Run '{run_id}' was not found."
                )

            manual = 0
            created = 0

            for row in rows:
                manual += 1

                review_note = (
                    "Repair triage: no configured target-side repair "
                    "executor is available; preserve comparison result "
                    "and require manual review."
                )

                row.notes = (
                    f"{row.notes or ''} {review_note}"
                ).strip()

                # ------------------------------------------------------
                # Prevent duplicate review decisions for the same run,
                # application and validation object.
                # ------------------------------------------------------
                existing = session.execute(
                    select(ReviewDecisionRecord).where(
                        ReviewDecisionRecord.run_id == run_id,
                        ReviewDecisionRecord.application_id
                        == run.application_id,
                        ReviewDecisionRecord.object_name
                        == row.metric_name,
                    )
                ).scalars().first()

                if existing is not None:
                    # Keep the existing review decision. Repair triage
                    # must not reset an already-reviewed decision.
                    continue

                # ------------------------------------------------------
                # Map the unresolved validation result to a review action.
                #
                # This is a proposed action only. It is NOT an automatic
                # repair and does NOT change the validation verdict.
                # ------------------------------------------------------
                row_status = str(
                    row.status or "INCONCLUSIVE"
                ).upper()

                if row_status == "BLOCKED":
                    proposed_action = "MANUAL_REDESIGN"
                elif str(row.category or "").lower() in {
                    "calculation",
                    "measure",
                }:
                    proposed_action = "DAX_MEASURE_MAPPING"
                else:
                    proposed_action = "MANUAL_REDESIGN"

                review = ReviewDecisionRecord(
                    tenant_id=tenant_id,
                    project_id=run.project_id,
                    application_id=run.application_id,
                    run_id=run_id,
                    object_name=row.metric_name,
                    object_type=row.category,
                    category=row.category,
                    status="PENDING",
                    reviewer=None,
                    justification=None,
                    source_language="Spotfire",
                    source_code=None,
                    target_language="Power BI",
                    target_code=None,
                    ai_rationale=(
                        row.notes
                        or (
                            "Comparison result requires "
                            "human review."
                        )
                    ),
                    risk_assessment=row_status,
                    affected_visuals=[],
                    proposed_by="AssureBI Repair Triage",
                    version=1,
                    resolved_at=None,
                )

                # ------------------------------------------------------
                # ReviewDecisionRecord in the current schema does not
                # manufacture an assessment ID. The validation metric
                # itself is the source evidence and is retained through
                # the run_id/object_name relationship.
                # ------------------------------------------------------
                session.add(review)
                session.flush()

                session.add(
                    DecisionAuditRecord(
                        tenant_id=tenant_id,
                        decision_id=review.id,
                        timestamp=datetime.now(
                            timezone.utc
                        ).strftime("%Y-%m-%d %H:%M"),
                        actor="AssureBI",
                        action="CREATED",
                        comment=(
                            f"Human review created from validation "
                            f"metric '{row.metric_name}' for run "
                            f"'{run_id}'. "
                            f"Proposed action: {proposed_action}."
                        ),
                    )
                )

                created += 1

            session.commit()

            return {
                "issues": len(rows),
                "automaticallyRepaired": 0,
                "manualReviewRequired": manual,
                "reviewDecisionsCreated": created,
            }

        except Exception:
            session.rollback()
            raise


def _current_oracle_version(
    tenant_id: str,
    application_id: str,
    snapshot_id: str | None,
) -> int:
    """
    The oracle version the comparison results should have been made under.

    Same rule as run_oracle.load_effective: the highest version of the run
    oracle, the old Business Oracle form and the journey oracle.

    The old code only looked at the old Business Oracle form, so a run that
    uses the run oracle (Stage 5 formulas / reference values / defect
    decisions) always looked "stale" and kept the Compare gate PENDING.
    """
    if not snapshot_id:
        return 0

    version = 0

    try:
        from app.desktop import run_oracle as _ro

        rec = _ro.load_raw(tenant_id, application_id, snapshot_id)
        if rec:
            version = max(version, int(rec.get("version", 1)))
    except Exception:  # noqa: BLE001
        pass

    try:
        from app.powerbi import oracle_store as _oracle_store

        old = _oracle_store.load_record(
            tenant_id, application_id, snapshot_id
        )
        if old:
            version = max(version, int(old.get("version", 1)))
    except Exception:  # noqa: BLE001
        pass

    try:
        from app.desktop import journey_oracle as _jo

        approved, jo_meta = _jo.approved_lookup(
            tenant_id, application_id, snapshot_id
        )
        if approved:
            version = max(version, int((jo_meta or {}).get("version", 1)))
    except Exception:  # noqa: BLE001
        pass

    return version


async def compute_certification_gates_for_run(
    run_id: str,
    project_id: str,
    application_id: str,
    tenant_id: str = DEFAULT_TENANT_ID,
    snapshot_id: str | None = None,
) -> list[CertificationGateRecord]:
    """
    Evaluate persisted comparison/replay outcomes and
    configured infrastructure gates for this run.

    Certification is intentionally strict:

    - PASS means the gate explicitly satisfied its threshold.
    - FAIL means the available assurance evidence explicitly
      failed the required threshold.
    - PENDING means required infrastructure, a business decision or
      deployment capability is not available yet.
    - Missing metrics/journeys do not become PASS.
    - Deployment and refresh remain PENDING until their real
      adapters are configured and executed.

    In Power BI Desktop mode one business gate is added from the
    Stage 5 run oracle: the legacy defects (every defect needs a
    decision; "Decide later" does not count). The run decision itself is
    not a separate gate: until the business owner chooses how the run is
    verified, the Compare gate cannot pass (a match is INCONCLUSIVE, never
    PASS, without that decision).

    The gates are a DERIVED view of the evidence, so this function is safe to
    run again and again (after a Stage 5 decision, after Retest, every time
    Stage 7 opens). It UPDATES the existing gate rows by their code instead of
    deleting and re-creating them, so a gate keeps the same id and the
    sign-offs that were recorded for it stay attached. A row whose code is no
    longer a gate (for example the removed "Business Run Decision") is deleted.
    """

    classified = await _load_classifications(
        tenant_id,
        application_id,
        snapshot_id,
    )

    from app.desktop.settings import enabled as _pbi_enabled

    desktop_mode = bool(_pbi_enabled())

    with SessionLocal() as session:
        set_tenant_context(
            session,
            tenant_id,
        )

        try:
            metrics = session.execute(
                select(ValidationMetricRecord).where(
                    ValidationMetricRecord.run_id == run_id,
                    ValidationMetricRecord.tenant_id == tenant_id,
                )
            ).scalars().all()

            journeys = session.execute(
                select(JourneyRecord).where(
                    JourneyRecord.run_id == run_id,
                    JourneyRecord.tenant_id == tenant_id,
                )
            ).scalars().all()

            # The gate rows that exist now, by code. They are updated in place
            # below (same id, same sign-offs). A duplicate row of the same code
            # (left by an older version of this function) is removed.
            existing_rows = session.execute(
                select(CertificationGateRecord).where(
                    CertificationGateRecord.application_id
                    == application_id,
                    CertificationGateRecord.run_id == run_id,
                    CertificationGateRecord.tenant_id == tenant_id,
                )
            ).scalars().all()

            existing_by_code: dict[str, CertificationGateRecord] = {}

            for existing_row in existing_rows:
                if existing_row.code in existing_by_code:
                    session.delete(existing_row)
                else:
                    existing_by_code[existing_row.code] = existing_row

            # -------------------------------------------------
            # STRUCTURAL / MAPPING
            # -------------------------------------------------
            total_objects = len(classified)

            unmatched = sum(
                1
                for _, rule, _ in classified
                if rule is None
            )

            automatic = sum(
                1
                for _, _, proposal in classified
                if proposal.tier == "GREEN"
            )

            structural_score = (
                round(
                    100
                    * (total_objects - unmatched)
                    / total_objects,
                    1,
                )
                if total_objects
                else 0.0
            )

            automatic_score = (
                round(
                    100 * automatic / total_objects,
                    1,
                )
                if total_objects
                else 0.0
            )

            # -------------------------------------------------
            # COMPARE / RETEST
            # -------------------------------------------------
            passed_metrics = sum(
                1
                for metric in metrics
                if str(metric.status).upper() == "PASS"
            )

            failed_metrics = sum(
                1
                for metric in metrics
                if str(metric.status).upper()
                in {"FAIL", "FAILED"}
            )

            blocked_metrics = sum(
                1
                for metric in metrics
                if str(metric.status).upper() == "BLOCKED"
            )

            inconclusive_metrics = sum(
                1
                for metric in metrics
                if str(metric.status).upper()
                == "INCONCLUSIVE"
            )

            non_passed_metrics = (
                failed_metrics
                + blocked_metrics
                + inconclusive_metrics
            )

            # Integrity checks (row counts) and KPI checks (totals, slices) are reported
            # separately so the reviewer can see load completeness apart from business correctness.
            integrity_ms = [
                m for m in metrics if "| check=INTEGRITY" in (m.notes or "")
            ]
            kpi_ms = [m for m in metrics if m not in integrity_ms]
            integrity_pass = sum(
                1 for m in integrity_ms if str(m.status).upper() == "PASS"
            )
            kpi_pass = sum(
                1 for m in kpi_ms if str(m.status).upper() == "PASS"
            )
            kpi_waiting = sum(
                1
                for m in kpi_ms
                if str(m.status).upper() == "INCONCLUSIVE"
            )

            # Results compared under another oracle version are stale (guide: changing a
            # business definition invalidates the affected comparison evidence).
            #
            # A BLOCKED result was never compared (the calculation could not be run), so it carries no
            # oracle version and cannot be "stale". It is reported as blocked below. Counting it here
            # used to hide the real reason ("1 result is blocked") behind a misleading "run Retest".
            current_oracle_v = _current_oracle_version(
                tenant_id, application_id, snapshot_id
            )
            stale_metrics = 0
            stale_names: list[str] = []
            for m in metrics:
                _n = m.notes or ""
                if str(m.status).upper() == "BLOCKED":
                    continue
                if "| check=" in _n:
                    _v = re.search(r"\|\s*oracle_v=(\d+)\b", _n)
                    if (int(_v.group(1)) if _v else 0) != current_oracle_v:
                        stale_metrics += 1
                        stale_names.append(str(m.metric_name))

            compare_score = (
                round(
                    100 * passed_metrics / len(metrics),
                    1,
                )
                if metrics
                else 0.0
            )

            # -------------------------------------------------
            # REPLAY / JOURNEYS
            # -------------------------------------------------
            passed_journeys = sum(
                1
                for journey in journeys
                if str(journey.status).upper() == "PASS"
            )

            failed_journeys = sum(
                1
                for journey in journeys
                if str(journey.status).upper()
                in {"FAIL", "FAILED"}
            )

            blocked_journeys = sum(
                1
                for journey in journeys
                if str(journey.status).upper() == "BLOCKED"
            )

            inconclusive_journeys = sum(
                1
                for journey in journeys
                if str(journey.status).upper()
                == "INCONCLUSIVE"
            )

            non_passed_journeys = (
                failed_journeys
                + blocked_journeys
                + inconclusive_journeys
            )

            journey_score = (
                round(
                    100 * passed_journeys / len(journeys),
                    1,
                )
                if journeys
                else 0.0
            )

            # Consistency rules of the last journey replay (adding a filter never raises a count,
            # clearing filters returns the starting totals). A failed rule blocks certification.
            rule_failures = 0
            if desktop_mode:
                try:
                    from app.desktop import store as _store

                    _jr = _store.read_json(
                        run_id, "journey_result.source.json"
                    ) or {}
                    rule_failures = int(
                        (_jr.get("verdict") or {}).get("rule_failures", 0)
                    )
                except Exception:  # noqa: BLE001
                    rule_failures = 0

            # -------------------------------------------------
            # RUN ORACLE (Stage 5): legacy defects
            # -------------------------------------------------
            defect_list: list[dict] = []
            if desktop_mode and snapshot_id:
                try:
                    from app.desktop import run_oracle as _ro

                    _rec = _ro.load_raw(
                        tenant_id, application_id, snapshot_id
                    )
                    defect_list = list(
                        ((_rec or {}).get("defects") or {}).values()
                    )
                except Exception:  # noqa: BLE001
                    defect_list = []

            open_defects = [
                d for d in defect_list if d.get("decision") in (None, "LATER")
            ]
            accepted_defects = [
                d for d in defect_list if d.get("decision") == "ACCEPT"
            ]
            corrected_defects = [
                d for d in defect_list if d.get("decision") == "CORRECT"
            ]
            decided_defects = len(defect_list) - len(open_defects)
            defect_score = (
                round(100 * decided_defects / len(defect_list), 1)
                if defect_list
                else 100.0
            )

            # -------------------------------------------------
            # CERTIFICATION GATE DEFINITIONS
            # -------------------------------------------------
            gate_defs = [
                (
                    "STRUCTURAL",
                    "Structural & Mapping Rules",
                    True,
                    100.0,
                    structural_score,
                    (
                        f"{unmatched} extracted object(s) "
                        "do not have a matching migration rule."
                        if unmatched
                        else (
                            "All extracted objects have matching "
                            "migration rules."
                            if total_objects
                            else
                            "No extracted objects were available "
                            "for structural certification."
                        )
                    ),
                ),
                (
                    "AUTOMATION",
                    "Automatic Mapping Coverage",
                    True,
                    70.0,
                    automatic_score,
                    (
                        f"{automatic} of {total_objects} "
                        "objects are eligible for automatic "
                        "mapping."
                        if total_objects
                        else
                        "No extracted objects were available "
                        "for automatic-mapping certification."
                    ),
                ),
            ]

            if desktop_mode:
                gate_defs.append(
                    (
                        "LEGACY_DEFECTS",
                        "Legacy Defects Decided",
                        True,
                        100.0,
                        defect_score,
                        (
                            f"{len(defect_list)} legacy defect(s): "
                            f"{len(accepted_defects)} accepted as documented "
                            f"exception(s), {len(corrected_defects)} "
                            f"corrected, {len(open_defects)} still open "
                            "(undecided or 'Decide later')."
                            if defect_list
                            else
                            "No legacy defects were recorded for this run."
                        ),
                    )
                )

            gate_defs.extend(
                [
                    (
                        "COMPARE",
                        "Compare / Retest Parity",
                        True,
                        100.0,
                        compare_score,
                        (
                            f"{passed_metrics} of {len(metrics)} "
                            "comparison result(s) passed. "
                            f"{failed_metrics} failed, "
                            f"{blocked_metrics} blocked, and "
                            f"{inconclusive_metrics} inconclusive. "
                            f"Integrity checks: {integrity_pass} of "
                            f"{len(integrity_ms)} passed. "
                            f"KPI checks: {kpi_pass} of {len(kpi_ms)} passed"
                            f", {kpi_waiting} waiting for an approved "
                            "oracle value."
                            if metrics
                            else
                            "No persisted comparison metrics are "
                            "available for certification."
                        ),
                    ),
                    (
                        "REPLAY",
                        "Interaction Replay",
                        True,
                        100.0,
                        journey_score,
                        (
                            f"{passed_journeys} of {len(journeys)} "
                            "journey(s) passed. "
                            f"{failed_journeys} failed, "
                            f"{blocked_journeys} blocked, and "
                            f"{inconclusive_journeys} inconclusive."
                            + (
                                f" {rule_failures} consistency rule(s) failed."
                                if rule_failures
                                else ""
                            )
                            if journeys
                            else
                            "No persisted replay journeys are "
                            "available for certification."
                        ),
                    ),
                    (
                        "DEPLOYMENT",
                        "Power BI Deployment",
                        True,
                        100.0,
                        0.0,
                        (
                            "Deployment adapter is not configured; "
                            "no live Power BI deployment was performed."
                        ),
                    ),
                    (
                        "REFRESH",
                        "Power BI/Fabric Refresh",
                        True,
                        100.0,
                        0.0,
                        (
                            "Refresh adapter is not configured; "
                            "no live Power BI/Fabric refresh was performed."
                        ),
                    ),
                ]
            )

            records: list[CertificationGateRecord] = []

            # -------------------------------------------------
            # CREATE OR UPDATE GATES
            # -------------------------------------------------
            for (
                code,
                name,
                mandatory,
                threshold,
                score,
                detail,
            ) in gate_defs:

                owner = "Migration Assurance Engine"

                if code in {
                    "DEPLOYMENT",
                    "REFRESH",
                }:
                    status = "PENDING"
                    reason = detail
                    if desktop_mode:
                        from app.desktop.persist import deployment_gate
                        status, reason = deployment_gate(
                            code, tenant_id, application_id, run_id
                        )
                        score = 100.0 if status == "PASS" else 0.0

                elif code == "LEGACY_DEFECTS":
                    owner = "Business approver"
                    if open_defects:
                        names = ", ".join(
                            str(d.get("name") or d.get("item_id"))
                            for d in open_defects[:5]
                        )
                        more = (
                            f" and {len(open_defects) - 5} more"
                            if len(open_defects) > 5
                            else ""
                        )
                        status = "PENDING"
                        reason = (
                            f"{len(open_defects)} legacy defect(s) have no "
                            f"final decision (accept or correct): "
                            f"{names}{more}."
                        )
                    else:
                        status = "PASS"
                        reason = None

                elif code == "COMPARE":
                    if not metrics:
                        status = "PENDING"
                        reason = (
                            "No comparison metrics were persisted; "
                            "certification cannot assume parity."
                        )

                    elif failed_metrics > 0:
                        status = "FAIL"
                        reason = (
                            f"{failed_metrics} comparison result(s) "
                            "failed."
                        )

                    elif stale_metrics > 0:
                        shown_names = ", ".join(stale_names[:3])
                        more_names = (
                            f" and {stale_metrics - 3} more"
                            if stale_metrics > 3
                            else ""
                        )
                        status = "PENDING"
                        reason = (
                            f"{stale_metrics} comparison result(s) were "
                            "compared under a different oracle version "
                            f"({shown_names}{more_names}; current version "
                            f"{current_oracle_v}). "
                            "Run Retest so the evidence matches the "
                            "current approved oracle."
                        )

                    elif blocked_metrics > 0:
                        status = "PENDING"
                        reason = (
                            f"{blocked_metrics} comparison result(s) "
                            "are blocked (the calculation could not be "
                            "run, so there is nothing to compare)."
                        )

                    elif inconclusive_metrics > 0:
                        status = "PENDING"
                        reason = (
                            f"{inconclusive_metrics} comparison "
                            f"result(s) are inconclusive."
                            + (
                                " The business owner has not yet chosen "
                                "how this run is verified (Stage 5), so a "
                                "match cannot count as a pass."
                                if kpi_waiting
                                else ""
                            )
                        )

                    elif passed_metrics == len(metrics):
                        status = "PASS"
                        reason = None

                    else:
                        status = "PENDING"
                        reason = (
                            "Comparison evidence did not reach an "
                            "explicit all-PASS state."
                        )

                elif code == "REPLAY":
                    if not journeys:
                        status = "PENDING"
                        reason = (
                            "No replay journeys were persisted; "
                            "certification cannot assume interaction "
                            "conformance."
                        )

                    elif failed_journeys > 0:
                        status = "FAIL"
                        reason = (
                            f"{failed_journeys} replay journey(s) "
                            "failed."
                        )

                    elif rule_failures > 0:
                        status = "FAIL"
                        reason = (
                            f"{rule_failures} journey consistency "
                            "rule(s) failed."
                        )

                    elif blocked_journeys > 0:
                        status = "PENDING"
                        reason = (
                            f"{blocked_journeys} replay journey(s) "
                            "are blocked."
                        )

                    elif inconclusive_journeys > 0:
                        status = "PENDING"
                        reason = (
                            f"{inconclusive_journeys} replay journey(s) "
                            "are inconclusive."
                        )

                    elif passed_journeys == len(journeys):
                        status = "PASS"
                        reason = None

                    else:
                        status = "PENDING"
                        reason = (
                            "Replay evidence did not reach an "
                            "explicit all-PASS state."
                        )

                else:
                    status = (
                        "PASS"
                        if score >= threshold
                        else "FAIL"
                    )

                    reason = (
                        None
                        if status == "PASS"
                        else detail
                    )

                    if (
                        code in {
                            "STRUCTURAL",
                            "AUTOMATION",
                        }
                        and total_objects == 0
                    ):
                        status = "PENDING"
                        reason = (
                            "No extracted objects are available; "
                            "certification cannot assume mapping coverage."
                        )

                record = existing_by_code.pop(code, None)

                if record is None:
                    record = CertificationGateRecord(
                        tenant_id=tenant_id,
                        project_id=project_id,
                        application_id=application_id,
                        run_id=run_id,
                        name=name,
                        code=code,
                        description=detail,
                        is_mandatory=mandatory,
                        status=status,
                        score_pct=score,
                        threshold_pct=threshold,
                        owner=owner,
                        failure_reason=reason,
                        evidence_ref=f"{code}-{run_id}",
                    )
                    session.add(record)

                else:
                    # Same row (same id, same sign-offs), new evidence.
                    record.project_id = project_id
                    record.name = name
                    record.description = detail
                    record.is_mandatory = mandatory
                    record.status = status
                    record.score_pct = score
                    record.threshold_pct = threshold
                    record.owner = owner
                    record.failure_reason = reason
                    record.evidence_ref = f"{code}-{run_id}"

                records.append(record)

            # A gate that no longer exists (for example "Business Run Decision").
            for obsolete in existing_by_code.values():
                session.delete(obsolete)

            session.commit()

            return records

        except Exception:
            session.rollback()
            raise