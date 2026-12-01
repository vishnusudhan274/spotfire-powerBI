"""Tableau side of the journey comparison, measured IN TABLEAU.

Tableau Desktop cannot be scripted like Spotfire Analyst, so the equivalent evidence is a results sheet:
  1. Download the template (GET /v1/desktop/runs/{run_id}/tableau/results-template). It lists every journey
     step and KPI with the exact filters of the plan and an empty value.
  2. In Tableau, apply the filters of each step and read the KPI; type the number into "value".
  3. Upload the file on the Journey page (same upload as the Spotfire results file).
The Replay stage then uses those numbers as the Tableau value of the three-way comparison. Without a file,
the Tableau value is computed from the source rows. Values are never guessed: a blank stays blank.
"""
from __future__ import annotations

import json

from app.desktop import spotfire_sheet as SS


def template(run_id: str, plan: dict) -> dict:
    return {
        "schema": "assurebi.tableau.results/1",
        "run_id": run_id,
        "executed_by": "",
        "instructions": ("For each entry: apply 'filters' in Tableau (cumulative, as listed; an empty list means "
                         "no filters / clear all), read the KPI named 'measure' and type the plain number into "
                         "'value' (no thousands separators). Leave 'value' null if you cannot read it."),
        "values": [{"key": r["key"], "journey": r["journey"], "step": r["step"], "action": r["action"],
                    "filters": r["filters"], "filterDefs": r["filter_defs"], "measure": r["measure"],
                    "expression": r["expression"], "value": None, "error": None}
                   for r in SS.plan_rows(plan)],
    }


def template_bytes(run_id: str, plan: dict) -> bytes:
    return json.dumps(template(run_id, plan), indent=2, ensure_ascii=False).encode("utf-8")
