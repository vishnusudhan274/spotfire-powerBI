import asyncio
from datetime import datetime, timezone

from app.db import Base, engine, migration_engine, SessionLocal
from app.rls import set_tenant_context
from app.db_models import (
    ProjectRecord, ApplicationRecord, RunRecord, StageRecord, RunEventRecord,
    ValidationMetricRecord, JourneyRecord, JourneyStepRecord,
    ReviewDecisionRecord, DecisionAuditRecord, CertificationGateRecord,
)
from app.services.inventory_service import save_inventory
from app.data.inventory_seed import FX_EXPOSURE_INVENTORY
from app.services.run_service import STAGE_DEFS
from app.tenant import DEFAULT_TENANT_ID

# The old seed invented a run (run-fx-104), metrics, journeys, a review decision and
# certification gates, and hardcoded coverage / decision counts on the application row.
# Those never matched the real pipeline, so the catalog looked out of sync.
# Leave this False so the catalog only shows what the real pipeline produced.
SEED_DEMO_RUN = False


def create_tables():
    # In Neon Serverless Postgres, DDL should run on the direct unpooled engine
    Base.metadata.create_all(bind=migration_engine)


def seed_projects_and_applications(tenant_id: str = DEFAULT_TENANT_ID):
    session = SessionLocal()
    try:
        set_tenant_context(session, tenant_id)
        project = session.get(ProjectRecord, "proj-global-fin")
        if project is None:
            session.add(ProjectRecord(
                id="proj-global-fin",
                tenant_id=tenant_id,
                name="Global Finance & Capital Markets",
                code="GFCM-2026",
                description="Enterprise migration of 34 core Spotfire analytical workbooks to Power BI.",
                target_workspace="Finance-Assurance-Prod-PBI",
                source_spotfire_version="TIBCO Spotfire 12.3 LTS",
                target_powerbi_mode="Import",
                user_role="engineer",
                status="ACTIVE",
            ))

        app = session.get(ApplicationRecord, "app-fx-exposure")
        if app is None:
            session.add(ApplicationRecord(
                id="app-fx-exposure",
                tenant_id=tenant_id,
                project_id="proj-global-fin",
                name="FX Risk & Currency Exposure Cockpit",
                source_alias="FX_Risk_Cockpit",
                source_technology="TIBCO Spotfire 12.3 LTS",
                target_technology="Microsoft Power BI (PBIR/TMDL)",
                spotfire_file_name="Treasury_FX_Exposure_v4.2.dxp",
                spotfire_file_size="48.6 MB",
                department="Corporate Treasury",
                criticality="CRITICAL_P1",
                status="READY",
                coverage_pct=0.0,
                latest_run_id=None,
                latest_run_status="NONE",
                active_decision_count=0,
                certification_status="NOT_STARTED",
            ))
        session.commit()
    finally:
        session.close()


def seed_run(tenant_id: str = DEFAULT_TENANT_ID):
    session = SessionLocal()
    try:
        set_tenant_context(session, tenant_id)
        if session.get(RunRecord, "run-fx-104") is not None:
            return

        run = RunRecord(
            id="run-fx-104",
            tenant_id=tenant_id,
            project_id="proj-global-fin",
            application_id="app-fx-exposure",
            run_number=104,
            version=1,
            status="RUNNING",
            current_stage="validation",
            triggered_by="Dr. A. Vance (Lead Assurance Architect)",
            trigger_type="MANUAL",
            total_metrics=128,
            passed_metrics=119,
            failed_metrics=3,
            inconclusive_metrics=4,
            blocked_metrics=2,
            started_at=datetime.now(timezone.utc),
        )
        session.add(run)
        session.flush()

        for key, name, order in STAGE_DEFS:
            if order < 4:
                session.add(StageRecord(
                    tenant_id=tenant_id,
                    run_id=run.id,
                    stage_key=key,
                    name=name,
                    order_index=order,
                    status="COMPLETED",
                    duration_seconds=20 + order * 10,
                    summary=f"{name} stage completed successfully.",
                    artifact_url=f"https://assurance.internal/artifacts/run-104/{key}.json",
                ))
            elif order == 4:
                session.add(StageRecord(
                    tenant_id=tenant_id,
                    run_id=run.id,
                    stage_key=key,
                    name=name,
                    order_index=order,
                    status="RUNNING",
                    duration_seconds=42,
                    summary="Evaluating slice-by-slice metric parity (128 slices across FX portfolios)...",
                ))
            else:
                session.add(StageRecord(
                    tenant_id=tenant_id,
                    run_id=run.id,
                    stage_key=key,
                    name=name,
                    order_index=order,
                    status="PENDING",
                    summary="Awaiting completion of upstream validation.",
                ))

        events = [
            ("09:15:04", "INFO", "upload", "Ingesting Spotfire DXP package binary (48.6 MB). SHA-256 verified."),
            ("09:15:32", "INFO", "extraction", "Extracted 290 canonical objects into sealed snapshot version 1."),
            ("09:16:10", "INFO", "assessment", "Evaluated rule catalog. Found 1 RED blocker (IronPython mutation) and 2 AMBER reviews."),
            ("09:18:40", "INFO", "validation", "Running slice reconciliation against target Power BI semantic model."),
            ("09:19:12", "WARN", "validation", 'Slice mismatch on [Net_MtM_EUR] for Tenor="3M". Variance: +0.024% exceeds tolerance.'),
            ("09:19:35", "ERROR", "validation", "Metric [Simulated_Stress_Pnl] returned BLOCKED: Missing What-If Parameter dependency."),
        ]
        for seq, (ts, level, stage, msg) in enumerate(events, start=1):
            session.add(RunEventRecord(
                tenant_id=tenant_id,
                run_id=run.id,
                seq=seq,
                timestamp=ts,
                level=level,
                stage=stage,
                message=msg,
            ))

        session.commit()
    finally:
        session.close()


def seed_validation_metrics(tenant_id: str = DEFAULT_TENANT_ID):
    session = SessionLocal()
    try:
        set_tenant_context(session, tenant_id)
        if session.query(ValidationMetricRecord).filter_by(tenant_id=tenant_id, run_id="run-fx-104").first():
            return

        rows = [
            dict(metric_name="Total Notional Outstanding (USD)", category="Volume", slice_context="All Currencies | EOD Baseline",
                 source_value="$1,452,890,000.00", target_value="$1,452,890,000.00", absolute_diff=0.0,
                 relative_diff_pct=0.0, tolerance_pct=0.001, status="PASS", evidence_id="ev-notional-001",
                 notes="Exact integer dollar match across 3.4M records."),
            dict(metric_name="Gross MtM Value (EUR)", category="Valuation", slice_context='Book = "FX_DERIVATIVES" & Region = "EMEA"',
                 source_value="€84,219,450.12", target_value="€84,219,442.80", absolute_diff=-7.32,
                 relative_diff_pct=0.0000086, tolerance_pct=0.01, status="PASS", evidence_id="ev-mtm-eur-002",
                 notes="Within micro-rounding tolerance for floating point conversions."),
            dict(metric_name="Net Delta Exposure (GBP/USD)", category="Greeks", slice_context='Pair = "GBP/USD" & Tenor = "3M"',
                 source_value="£18,920,400.00", target_value="£18,945,800.00", absolute_diff=25400.0,
                 relative_diff_pct=0.134, tolerance_pct=0.05, status="FAIL", evidence_id="ev-delta-fail-003",
                 notes="Variance +0.134% breaches 0.05% tolerance. Root cause: Holiday calendar convention discrepancy in Spotfire custom curve."),
            dict(metric_name="Simulated Stress PnL (-100bps)", category="Stress Testing", slice_context='Shock = -100bps & Currency = "JPY"',
                 source_value="-$4,890,200.00", target_value="NULL (Calculation Error)", absolute_diff=-4890200.0,
                 relative_diff_pct=100.0, tolerance_pct=0.01, status="BLOCKED", evidence_id="ev-stress-block-004",
                 notes="IronPython scenario logic missing in target model. Awaiting Decision dec-shock-02 approval."),
            dict(metric_name="Day-1 Realized PnL", category="PnL", slice_context="SettlementDate = 2026-09-21",
                 source_value="$342,109.50", target_value="$342,118.20", absolute_diff=8.70,
                 relative_diff_pct=0.0025, tolerance_pct=0.01, status="PASS", evidence_id="ev-pnl-pass-005",
                 notes="Cumulative running total parity confirmed."),
            dict(metric_name="Exotic Barrier Option Vega", category="Exotics", slice_context='Subtype = "Knock-Out Barrier"',
                 source_value="4,892.40", target_value="5,102.10", absolute_diff=209.70,
                 relative_diff_pct=4.28, tolerance_pct=0.10, status="INCONCLUSIVE", evidence_id="ev-vega-incon-006",
                 notes="Black-Scholes analytic approximation in DAX vs numerical binomial tree in Spotfire DLL."),
            dict(metric_name="Counterparty Credit Risk Exposure (PFE)", category="Credit Risk", slice_context='Rating = "BBB" | Percentile = 95th',
                 source_value="$62,400,000.00", target_value="$62,398,500.00", absolute_diff=-1500.0,
                 relative_diff_pct=0.0024, tolerance_pct=0.02, status="PASS", evidence_id="ev-pfe-pass-007",
                 notes="Quantile calculation aligned."),
        ]
        for r in rows:
            session.add(ValidationMetricRecord(tenant_id=tenant_id, run_id="run-fx-104", **r))
        session.commit()
    finally:
        session.close()


def seed_journeys(tenant_id: str = DEFAULT_TENANT_ID):
    session = SessionLocal()
    try:
        set_tenant_context(session, tenant_id)
        if session.get(JourneyRecord, "jrn-1") is not None:
            return

        j1 = JourneyRecord(
            id="jrn-1",
            tenant_id=tenant_id,
            run_id="run-fx-104",
            name="Executive Daily Treasury Liquidity & Exposure Review",
            persona="Head of Global Treasury",
            description="Simulates the daily routine: user selects European timezone, filters to EUR & GBP portfolios, inspects net cash position, and drills into 3M forward contracts.",
            total_steps=5,
            passed_steps=5,
            status="PASS",
            execution_time_sec=4.8,
        )
        session.add(j1)
        session.flush()

        j1_steps = [
            (1, "TAB_SWITCH", 'Navigate to "Executive Summary" Dashboard Tab',
             "Tab visual container rendered with 4 KPI cards and 1 geographic bubble map.",
             "All visuals mounted cleanly within 640ms.", "PASS", 640, "trace-tab-1"),
            (2, "FILTER", 'Apply Region Slicer = ["EMEA", "UK"]',
             "Filtered rowcount = 1,120,440. Total notional updates to €640M.",
             "Filter propagated across DirectQuery context. Matched exact row count.", "PASS", 410, "trace-flt-2"),
            (3, "METRIC_ASSERTION", 'Assert KPI "Net MtM Position" equals €84,219,442.80 (tolerance ±0.01%)',
             "€84,219,450.12 (Spotfire target)", "€84,219,442.80 (-0.000086% diff)", "PASS", 120, "trace-assert-3"),
            (4, "DRILLDOWN", 'Cross-highlight Currency Pair = "EUR/USD" on Bar Chart',
             "Scatter plot detail table filters to 412 forward deals.",
             "Interactive cross-filtering completed with 412 rows highlighted.", "PASS", 820, "trace-drill-4"),
            (5, "BOOKMARK", 'Trigger "Save Treasury EOD Snapshot" bookmark state',
             "Selected slicer state persisted in Power BI session state.",
             "Bookmark state committed successfully.", "PASS", 310, "trace-bm-5"),
        ]
        for step_num, action, desc, exp, act, status_, dur, trace in j1_steps:
            session.add(JourneyStepRecord(
                tenant_id=tenant_id,
                journey_id=j1.id,
                step_number=step_num,
                action_type=action,
                description=desc,
                expected_state=exp,
                actual_state=act,
                status=status_,
                duration_ms=dur,
                trace_snapshot_id=trace,
            ))

        j2 = JourneyRecord(
            id="jrn-2",
            tenant_id=tenant_id,
            run_id="run-fx-104",
            name="Risk Analyst Shock & Stress Scenario Simulation",
            persona="Senior FX Risk Officer",
            description="Simulates adjusting the basis point currency shock slider to +150 bps on JPY and evaluating tail-risk losses.",
            total_steps=4,
            passed_steps=2,
            status="FAIL",
            execution_time_sec=3.2,
        )
        session.add(j2)
        session.flush()

        j2_steps = [
            (1, "TAB_SWITCH", 'Navigate to "Stress Testing & Scenarios" Tab',
             "Scenario visual with interactive sliders for BPS shock.",
             "Tab rendered with What-If slider control.", "PASS", 510, "trace-tab-stress"),
            (2, "FILTER", 'Adjust Shock Slider "FXShockMagnitudeBps" from 0 to +150 bps',
             "What-If DAX measure recalculates simulated net MtM curve.",
             "DAX measure evaluated with +150 parameter value.", "PASS", 290, "trace-flt-shock"),
            (3, "METRIC_ASSERTION", "Assert Simulated Stress Loss on JPY equals -$4.89M ± 0.05%",
             "-$4,890,200.00",
             "NULL / Error: Expression references unmapped IronPython table modification", "FAIL", 80, "trace-err-shock"),
            (4, "DRILLDOWN", "View Top 10 Counterparties contributing to stress loss",
             "Table populated with counterparties sorted by marginal loss.",
             "Action blocked due to upstream metric failure in step 3.", "BLOCKED", 0, "trace-block-drill"),
        ]
        for step_num, action, desc, exp, act, status_, dur, trace in j2_steps:
            session.add(JourneyStepRecord(
                tenant_id=tenant_id,
                journey_id=j2.id,
                step_number=step_num,
                action_type=action,
                description=desc,
                expected_state=exp,
                actual_state=act,
                status=status_,
                duration_ms=dur,
                trace_snapshot_id=trace,
            ))

        session.commit()
    finally:
        session.close()


def seed_review_decisions(tenant_id: str = DEFAULT_TENANT_ID):
    session = SessionLocal()
    try:
        set_tenant_context(session, tenant_id)
        if session.get(ReviewDecisionRecord, "dec-shock-02") is not None:
            return

        d1 = ReviewDecisionRecord(
            id="dec-shock-02",
            tenant_id=tenant_id,
            project_id="proj-global-fin",
            application_id="app-fx-exposure",
            object_name="Script_SimulateFXShock",
            object_type="script",
            category="IRONPYTHON_SCRIPT",
            status="PENDING",
            source_language="Spotfire IronPython 2.7 (DOM Mutation)",
            source_code="# Spotfire Legacy Action Script",
            target_language="Power BI DAX What-If Measure + Disconnected Parameter Table",
            target_code="table 'FX Shock Scenario' = GENERATESERIES(-500, 500, 25)",
            ai_rationale="Transpiled into a non-destructive DAX measure using a What-If parameter table.",
            risk_assessment="HIGH",
            affected_visuals=["Visual: Simulated Stress Curve Visual"],
            proposed_by="AI Transpiler Engine v3.4",
            reviewer="Unassigned",
            version=1,
        )
        session.add(d1)
        session.flush()

        session.add(DecisionAuditRecord(
            tenant_id=tenant_id,
            decision_id=d1.id,
            timestamp="2026-09-22 09:16",
            actor="AI Transpiler Engine v3.4",
            action="PROPOSED_TRANSLATION",
            comment="Automated synthesis generated DAX What-If measure.",
        ))

        session.commit()
    finally:
        session.close()


def seed_certification_gates(tenant_id: str = DEFAULT_TENANT_ID):
    session = SessionLocal()
    try:
        set_tenant_context(session, tenant_id)
        if session.query(CertificationGateRecord).filter_by(tenant_id=tenant_id, application_id="app-fx-exposure").first():
            return

        now = datetime.now(timezone.utc)
        gates = [
            dict(id="gate-structural", name="1. Structural & Model Integrity Gate", code="STRUCTURAL",
                 description="100% of tables, types, and relationships verified.",
                 is_mandatory=True, status="PASS", score_pct=100.0, threshold_pct=100.0,
                 owner="Marcus Brody (Lead Data Architect)", signed_off_by="Marcus Brody",
                 signed_off_at=now, evidence_ref="EVID-STRUC-9912"),
            dict(id="gate-data", name="2. Data Parity & Row Parity Gate", code="DATA",
                 description="Total row counts and aggregations match Spotfire.",
                 is_mandatory=True, status="PASS", score_pct=99.98, threshold_pct=99.95,
                 owner="Sarah Chen (Data Quality Assurance)", signed_off_by="Sarah Chen",
                 signed_off_at=now, evidence_ref="EVID-DATA-4401"),
            dict(id="gate-business", name="3. Business Logic & KPI Reconciliation Gate", code="BUSINESS",
                 description="All finance calculations verified.",
                 is_mandatory=True, status="FAIL", score_pct=92.4, threshold_pct=100.0,
                 owner="Elena Rostova (Lead Treasury Validator)",
                 failure_reason="Metric [Simulated Stress PnL] is blocked pending architectural sign-off.",
                 evidence_ref="EVID-BUS-7823"),
            dict(id="gate-journey", name="4. User Journey Replay & UX Gate", code="JOURNEY",
                 description="End-user navigation journeys pass without visual errors.",
                 is_mandatory=True, status="FAIL", score_pct=77.8, threshold_pct=100.0,
                 owner="David Kim (Head of Analytics QA)",
                 failure_reason='Journey failed on Step 3.',
                 evidence_ref="EVID-JRN-1102"),
            dict(id="gate-security", name="5. Security & Row-Level Security (RLS) Gate", code="SECURITY",
                 description="Permissions map 1:1 to Power BI RLS roles.",
                 is_mandatory=True, status="PASS", score_pct=100.0, threshold_pct=100.0,
                 owner="Priya Patel (SecOps & Compliance)", signed_off_by="Priya Patel",
                 signed_off_at=now, evidence_ref="EVID-SEC-3390"),
            dict(id="gate-performance", name="6. Performance & Latency SLA Gate", code="PERFORMANCE",
                 description="P95 render time under 2.0s under load.",
                 is_mandatory=True, status="PASS", score_pct=96.0, threshold_pct=90.0,
                 owner="Alex Thorne (Performance Engineering)", signed_off_by="Alex Thorne",
                 signed_off_at=now, evidence_ref="EVID-PERF-8819"),
            dict(id="gate-regression", name="7. Regression & Historical Snapshot Gate", code="REGRESSION",
                 description="Historical snapshots replicate exported values.",
                 is_mandatory=False, status="PASS", score_pct=98.6, threshold_pct=95.0,
                 owner="Financial Audit Committee", signed_off_by="Audit Bot v2",
                 signed_off_at=now, evidence_ref="EVID-REG-2010"),
        ]
        for g in gates:
            session.add(CertificationGateRecord(
                tenant_id=tenant_id,
                project_id="proj-global-fin",
                application_id="app-fx-exposure",
                run_id="run-fx-104",
                **g,
            ))
        session.commit()
    finally:
        session.close()


async def seed_all():
    create_tables()
    seed_projects_and_applications()
    try:
        await save_inventory(
            tenant_id=DEFAULT_TENANT_ID,
            project_id="proj-global-fin",
            application_id="app-fx-exposure",
            items=FX_EXPOSURE_INVENTORY,
            source_hash="sha256-seed-fx-exposure-manifest",
        )
    except Exception:
        pass
    if SEED_DEMO_RUN:
        seed_run()
        seed_validation_metrics()
        seed_journeys()
        seed_review_decisions()
        seed_certification_gates()