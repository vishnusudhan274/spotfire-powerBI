from __future__ import annotations

import json
import os
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any


@dataclass
class MetricExpectation:
    metric_id: str
    metric_name: str
    category: str
    kind: str
    unit: str
    filter_state: str

    spotfire_value: str | None
    oracle_value: str | None

    tolerance_pct: str
    absolute_tolerance: str

    approval_ref: str | None
    oracle_version: int | None

    def decimal_spotfire(self) -> Decimal | None:
        return _decimal_or_none(self.spotfire_value)

    def decimal_oracle(self) -> Decimal | None:
        return _decimal_or_none(self.oracle_value)


@dataclass
class JourneyExpectation:
    run_id: str
    journey_id: str
    name: str
    persona: str
    steps: list[dict[str, Any]]


class AssuranceDataProvider:
    """
    Source/oracle provider for AssureBI.

    Current mode:
        FIXTURE

    The existing journey_expected.json is used as the temporary
    approved source/oracle dataset.

    Future modes:
        SPOTFIRE
        API
        SEMANTIC_MODEL

    The comparator and browser journey do not need to change when
    the source is replaced.
    """

    def __init__(self, expected_file: str | Path | None = None):
        self.mode = os.getenv("ASSUREBI_DATA_MODE", "FIXTURE").upper()

        if expected_file:
            self.expected_file = Path(expected_file)
        else:
            backend_root = Path(__file__).resolve().parents[2]

            self.expected_file = Path(
                os.getenv(
                    "ASSUREBI_EXPECTED_FILE",
                    str(
                        backend_root
                        / "journey_runner"
                        / "journey_expected.json"
                    ),
                )
            )

    # ------------------------------------------------------------------
    # Journey expectation loading
    # ------------------------------------------------------------------

    def load_journey_expectation(self) -> JourneyExpectation:
        if self.mode == "FIXTURE":
            return self._load_fixture()

        if self.mode == "SPOTFIRE":
            raise NotImplementedError(
                "SPOTFIRE mode is not connected yet. "
                "Use FIXTURE mode until the Spotfire adapter is available."
            )

        if self.mode == "API":
            raise NotImplementedError(
                "API mode is not connected yet."
            )

        if self.mode == "SEMANTIC_MODEL":
            raise NotImplementedError(
                "SEMANTIC_MODEL mode is not connected yet. "
                "The Power BI/Fabric semantic-model adapter must be configured."
            )

        raise ValueError(
            f"Unsupported ASSUREBI_DATA_MODE: {self.mode}"
        )

    def _load_fixture(self) -> JourneyExpectation:
        if not self.expected_file.exists():
            raise FileNotFoundError(
                f"Journey expectation file not found: "
                f"{self.expected_file}"
            )

        with self.expected_file.open(
            "r",
            encoding="utf-8-sig",
        ) as file:
            payload = json.load(file)

        return JourneyExpectation(
            run_id=str(payload.get("run_id", "")),
            journey_id=str(payload.get("journey_id", "")),
            name=str(payload.get("name", "")),
            persona=str(payload.get("persona", "")),
            steps=payload.get("steps", []),
        )

    # ------------------------------------------------------------------
    # Metric access
    # ------------------------------------------------------------------

    def get_step(self, step_number: int) -> dict[str, Any] | None:
        journey = self.load_journey_expectation()

        for step in journey.steps:
            if int(step.get("step_number", -1)) == int(step_number):
                return step

        return None

    def get_metric(
        self,
        step_number: int,
        metric_id: str,
    ) -> MetricExpectation | None:

        step = self.get_step(step_number)

        if not step:
            return None

        for metric in step.get("metrics", []):
            if metric.get("metric_id") == metric_id:
                return MetricExpectation(
                    metric_id=str(metric.get("metric_id", "")),
                    metric_name=str(metric.get("metric_name", "")),
                    category=str(metric.get("category", "")),
                    kind=str(metric.get("kind", "")),
                    unit=str(metric.get("unit", "")),
                    filter_state=str(metric.get("filter_state", "")),
                    spotfire_value=_string_or_none(
                        metric.get("spotfire_value")
                    ),
                    oracle_value=_string_or_none(
                        metric.get("oracle_value")
                    ),
                    tolerance_pct=str(
                        metric.get("tolerance_pct", "0")
                    ),
                    absolute_tolerance=str(
                        metric.get("absolute_tolerance", "0")
                    ),
                    approval_ref=_string_or_none(
                        metric.get("approval_ref")
                    ),
                    oracle_version=_int_or_none(
                        metric.get("oracle_version")
                    ),
                )

        return None

    def get_all_metrics(self) -> list[MetricExpectation]:
        journey = self.load_journey_expectation()

        results: list[MetricExpectation] = []

        for step in journey.steps:
            step_number = int(step.get("step_number", 0))

            for metric in step.get("metrics", []):
                metric_id = str(metric.get("metric_id", ""))

                value = self.get_metric(
                    step_number=step_number,
                    metric_id=metric_id,
                )

                if value:
                    results.append(value)

        return results

    # ------------------------------------------------------------------
    # Source/oracle separation
    # ------------------------------------------------------------------

    def get_spotfire_value(
        self,
        step_number: int,
        metric_id: str,
    ) -> str | None:

        metric = self.get_metric(step_number, metric_id)

        if not metric:
            return None

        return metric.spotfire_value

    def get_oracle_value(
        self,
        step_number: int,
        metric_id: str,
    ) -> str | None:

        metric = self.get_metric(step_number, metric_id)

        if not metric:
            return None

        return metric.oracle_value

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------

    def validate_expectation(
        self,
        step_number: int,
        metric_id: str,
    ) -> dict[str, Any]:

        metric = self.get_metric(
            step_number=step_number,
            metric_id=metric_id,
        )

        if metric is None:
            return {
                "status": "BLOCKED",
                "reason": "Metric expectation not found",
                "step_number": step_number,
                "metric_id": metric_id,
            }

        if metric.oracle_value is None:
            return {
                "status": "BLOCKED",
                "reason": "Approved oracle value is missing",
                "step_number": step_number,
                "metric_id": metric_id,
            }

        if metric.approval_ref is None:
            return {
                "status": "BLOCKED",
                "reason": "Oracle approval reference is missing",
                "step_number": step_number,
                "metric_id": metric_id,
            }

        return {
            "status": "PASS",
            "reason": "Approved expectation is available",
            "step_number": step_number,
            "metric_id": metric_id,
            "spotfire_value": metric.spotfire_value,
            "oracle_value": metric.oracle_value,
            "approval_ref": metric.approval_ref,
            "oracle_version": metric.oracle_version,
        }


def _string_or_none(value: Any) -> str | None:
    if value is None:
        return None

    return str(value)


def _int_or_none(value: Any) -> int | None:
    if value is None:
        return None

    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _decimal_or_none(value: Any) -> Decimal | None:
    if value is None:
        return None

    try:
        decimal_value = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None

    if not decimal_value.is_finite():
        return None

    return decimal_value