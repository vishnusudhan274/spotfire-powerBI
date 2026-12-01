"""Assessment rules for Tableau objects.

They key on the Tableau-specific subType written by services/tableau_service.py
("Tableau LOD FIXED", "Tableau Table Calc", ...), so Spotfire objects never match them.
build_default_rule_catalog() puts these FIRST, before the generic type-based rules.

Policy (same as the Spotfire rules): anything that cannot be translated and proven
automatically is AMBER (needs review) or RED (manual redesign) - never guessed GREEN.
"""
from __future__ import annotations

import re

from app.models import InventoryItem
from app.rules.base import Rule, RuleProposal, compute_confidence


def _sub(item: InventoryItem) -> str:
    return item.subType or ""


class TableauDataSourceRule(Rule):
    rule_id = "tableau-datasource-to-table-v1"

    def matches(self, item):
        return item.type == "table" and _sub(item) == "Tableau Data Source"

    def propose(self, item):
        return RuleProposal(
            self.rule_id, "GREEN", compute_confidence(item, 94),
            f"'{item.name}' is a Tableau physical table. It maps to a Power Query source table; "
            "the row data is read from the uploaded workbook (.twbx) or the configured data folder.",
            "Power Query M source table + semantic-model table (TMDL).", "AUTO_TRANSPILE")


class TableauAggregateRule(Rule):
    rule_id = "tableau-simple-aggregate-to-dax-v1"

    def matches(self, item):
        return item.type == "calculation" and _sub(item) == "Tableau Aggregate"

    def propose(self, item):
        return RuleProposal(
            self.rule_id, "GREEN", compute_confidence(item, 93),
            "Plain Tableau aggregate (SUM/AVG/MIN/MAX/COUNT/COUNTD, optionally combined with + - * /). "
            "The Build stage translates it to a DAX measure and Stage 5 proves it against the source rows.",
            "DAX measure, e.g. SUM('table'[col]) / SUM('table'[col2]).", "AUTO_TRANSPILE")


class TableauRowLevelRule(Rule):
    rule_id = "tableau-row-level-calc-review-v1"

    def matches(self, item):
        return item.type == "calculation" and _sub(item) == "Tableau Row-Level"

    def propose(self, item):
        return RuleProposal(
            self.rule_id, "AMBER", compute_confidence(item, 80),
            "Row-level Tableau calculation (no aggregation). Needs a calculated column or an iterator "
            "measure (SUMX); null handling and data type must be confirmed.",
            "DAX calculated column, or SUMX/AVERAGEX measure.", "DAX_MEASURE_MAPPING")


class TableauParameterDrivenRule(Rule):
    rule_id = "tableau-parameter-calc-review-v1"

    def matches(self, item):
        return item.type == "calculation" and _sub(item) == "Tableau Parameter-Driven"

    def propose(self, item):
        return RuleProposal(
            self.rule_id, "AMBER", compute_confidence(item, 72),
            "Calculation driven by a Tableau parameter (requires review). It needs a Power BI What-If or "
            "field parameter plus a measure that reads SELECTEDVALUE; the parameter's current value must "
            "be fixed for any parity check.",
            "What-If / field parameter + DAX measure using SELECTEDVALUE().", "DAX_MEASURE_MAPPING")


class TableauLodFixedRule(Rule):
    rule_id = "tableau-lod-fixed-to-calculate-allexcept-v1"

    def matches(self, item):
        return item.type == "calculation" and _sub(item) == "Tableau LOD FIXED"

    def propose(self, item):
        return RuleProposal(
            self.rule_id, "AMBER", compute_confidence(item, 74),
            "FIXED LOD computes at the listed dimensions and ignores the view's dimension filters. "
            "It is translated to CALCULATE(<agg>, ALLEXCEPT(table, dims...)) when an outer aggregate "
            "(SUM / AVG / MIN / MAX ...) is wrapped around it, and its value is checked against the source rows "
            "in Metric Parity. A FIXED LOD used on its own (no outer aggregate) is reported BLOCKED: "
            "its meaning depends on the worksheet.",
            "DAX: CALCULATE(<aggregation>, ALLEXCEPT('table', 'table'[dim]...))", "DAX_MEASURE_MAPPING")


class TableauLodIncludeRule(Rule):
    rule_id = "tableau-lod-include-to-averagex-v1"

    def matches(self, item):
        return item.type == "calculation" and _sub(item) == "Tableau LOD INCLUDE"

    def propose(self, item):
        return RuleProposal(
            self.rule_id, "AMBER", compute_confidence(item, 66),
            "INCLUDE LOD adds a dimension to the view's level. When it is the direct argument of an outer "
            "aggregate it is translated to an iterator over that dimension inside the current filters, e.g. "
            "AVERAGEX(SUMMARIZE(table, table[dim]), CALCULATE(<agg>)), and checked against the source rows. "
            "Used on its own (no outer aggregate) it depends on the worksheet's dimensions and is reported BLOCKED.",
            "DAX: AVERAGEX/SUMX(SUMMARIZE('table', 'table'[dim]), CALCULATE(<aggregation>))", "DAX_MEASURE_MAPPING")


class TableauLodExcludeRule(Rule):
    rule_id = "tableau-lod-exclude-to-removefilters-v1"

    def matches(self, item):
        return item.type == "calculation" and _sub(item) == "Tableau LOD EXCLUDE"

    def propose(self, item):
        return RuleProposal(
            self.rule_id, "AMBER", compute_confidence(item, 70),
            "EXCLUDE LOD removes a dimension from the view's level (typically a share-of-total). Inside an outer "
            "aggregate it is evaluated at the KPI level, where no dimension is left to remove, so it equals the "
            "inner aggregate over the filtered rows. Its real meaning (the share of each member) only exists in "
            "a worksheet with that dimension, so it is reported BLOCKED when used on its own and needs a "
            "worksheet-level check.",
            "DAX: CALCULATE(<aggregation>, REMOVEFILTERS('table'[dim]))", "DAX_MEASURE_MAPPING")


class TableauTableCalcRule(Rule):
    rule_id = "tableau-table-calc-review-v1"
    _DAX_FRIENDLY = re.compile(r"\b(RUNNING_\w+|RANK\w*)\s*\(", re.I)

    def matches(self, item):
        return item.type == "script" and _sub(item) == "Tableau Table Calc"

    def propose(self, item):
        expr = item.expressionOrCode or ""
        if self._DAX_FRIENDLY.search(expr):
            return RuleProposal(
                self.rule_id, "AMBER", compute_confidence(item, 60),
                "Tableau table calculation (RUNNING_* / RANK) depends on the worksheet's "
                "partitioning and addressing (requires review). Known DAX patterns exist "
                "(window running total, RANKX) but must be rebuilt against the visual's grain.",
                "DAX: running total via CALCULATE + FILTER(ALL(date)...), RANK via RANKX(ALLSELECTED(dim), ...)",
                "MANUAL_REDESIGN")
        return RuleProposal(
            self.rule_id, "RED", compute_confidence(item, 35),
            "Tableau table calculation (WINDOW_*, LOOKUP, INDEX, TOTAL, PREVIOUS_VALUE ...) that "
            "cannot directly auto-transpile: it depends on the worksheet layout.",
            "Redesign with DAX window functions (OFFSET/WINDOW/INDEX) on the specific visual.",
            "MANUAL_REDESIGN", is_blocker=True,
            blocker_details="Table calculation needs a manual redesign against the target visual before certification.")


class TableauCustomSqlRule(Rule):
    rule_id = "tableau-custom-sql-to-native-query-v1"

    def matches(self, item):
        return item.type == "script" and _sub(item) == "Tableau Custom SQL"

    def propose(self, item):
        return RuleProposal(
            self.rule_id, "AMBER", compute_confidence(item, 62),
            "Custom SQL in a Tableau data source (requires review): move to a Power Query native "
            "query or a database view; credentials and query folding must be confirmed.",
            "Power Query native query (Value.NativeQuery) or a source view.", "MANUAL_REDESIGN")


class TableauParameterRule(Rule):
    rule_id = "tableau-parameter-to-whatif-v1"

    def matches(self, item):
        return item.type == "parameter" and _sub(item).startswith("Tableau Parameter")

    def propose(self, item):
        if "(range)" in _sub(item):
            return RuleProposal(
                self.rule_id, "GREEN", compute_confidence(item, 92),
                "Numeric range parameter maps cleanly to a Power BI What-If parameter.",
                "What-If parameter: GENERATESERIES(min, max, step)", "AUTO_TRANSPILE")
        return RuleProposal(
            self.rule_id, "AMBER", compute_confidence(item, 78),
            "List / free-form parameter (requires review): use a field parameter or a disconnected "
            "table with a slicer, read with SELECTEDVALUE.",
            "Disconnected table + slicer, or field parameter.", "DAX_MEASURE_MAPPING")


class TableauWorksheetRule(Rule):
    rule_id = "tableau-worksheet-to-visual-v1"

    def matches(self, item):
        return item.type == "visual" and _sub(item).startswith("Tableau Worksheet")

    def propose(self, item):
        return RuleProposal(
            self.rule_id, "AMBER", compute_confidence(item, 80),
            "Tableau worksheet maps to a native Power BI visual by mark type (Bar, Line, Pie, ...). "
            "Axis, sort, colour and filter settings must be verified visually.",
            "Closest native Power BI visual with the same fields and filters.", "VISUAL_MAPPING")


class TableauDashboardRule(Rule):
    rule_id = "tableau-dashboard-to-report-page-v1"

    def matches(self, item):
        return item.type == "visual" and _sub(item) == "Tableau Dashboard"

    def propose(self, item):
        return RuleProposal(
            self.rule_id, "AMBER", compute_confidence(item, 78),
            "Tableau dashboard maps to a Power BI report page; quick filters become slicers and "
            "dashboard actions need to be rebuilt as cross-filtering, drill-through or bookmarks.",
            "Report page with the worksheet visuals + slicers.", "VISUAL_MAPPING")


class TableauColumnRule(Rule):
    rule_id = "tableau-column-to-model-column-v1"

    def matches(self, item):
        return item.type == "column" and _sub(item).startswith("Tableau Column")

    def propose(self, item):
        return RuleProposal(
            self.rule_id, "GREEN", compute_confidence(item, 95),
            f"Physical column of a Tableau data source ({_sub(item)[len('Tableau Column ('):-1]}). It carries "
            "through as a model column; Tableau and Power BI data types map one to one for string, number, "
            "boolean and date.",
            "Semantic model column, type-mapped from the Tableau data type.", "AUTO_TRANSPILE")


class TableauJoinRule(Rule):
    rule_id = "tableau-join-to-relationship-v1"

    def matches(self, item):
        return item.type == "relationship" and _sub(item).startswith("Tableau Join")

    def propose(self, item):
        inner = "(inner)" in _sub(item)
        return RuleProposal(
            self.rule_id, "AMBER", compute_confidence(item, 72 if inner else 62),
            "Tableau physical join. Power BI models use relationships, not row-level joins: an inner join "
            "can change which rows exist (rows without a match are dropped in Tableau, but kept in a Power BI "
            "relationship), and left/right/full joins need a different model shape. The join type and the "
            "key columns must be confirmed before generation.",
            "Model relationship (explicit cardinality and filter direction), or a merged query in Power Query "
            "when the row set must match the join exactly.", "DAX_MEASURE_MAPPING")


class TableauRelationshipRule(Rule):
    rule_id = "tableau-relationship-to-model-v1"

    def matches(self, item):
        return item.type == "relationship" and _sub(item) == "Tableau Relationship"

    def propose(self, item):
        return RuleProposal(
            self.rule_id, "AMBER", compute_confidence(item, 78),
            "Tableau relationship (logical layer): the join is chosen per worksheet at query time. A Power BI "
            "relationship is fixed, so cardinality and filter direction must be confirmed.",
            "Model relationship (single-direction filter propagation, explicit cardinality).", "DAX_MEASURE_MAPPING")


class TableauFilterRule(Rule):
    rule_id = "tableau-filter-to-visual-filter-v1"

    def matches(self, item):
        return item.type == "filter" and _sub(item).startswith("Tableau Filter")

    def propose(self, item):
        kind = _sub(item)[len("Tableau Filter ("):-1]
        if kind in ("categorical", "range"):
            return RuleProposal(
                self.rule_id, "GREEN", compute_confidence(item, 86),
                f"Tableau {kind} filter. A member list or numeric range becomes a visual-level filter; its effect "
                "is proven by the user-journey replay in Stage 6.",
                "Visual-level filter (list of values / range).", "AUTO_TRANSPILE")
        why = {"context": "A context filter runs before FIXED level-of-detail expressions, so it changes their "
                          "result; recreate it as a report/page filter and re-check the LODs.",
               "top N": "A Top N filter ranks inside the view; it needs a Top N visual filter or a RANKX measure.",
               "relative date": "A relative-date filter moves with today's date; use a relative-date slicer.",
               "condition": "A condition / formula filter must be rebuilt as a measure-based filter."}.get(
            kind, "This filter type has no direct equivalent and must be rebuilt by hand.")
        return RuleProposal(
            self.rule_id, "AMBER", compute_confidence(item, 60),
            f"Tableau {kind} filter (requires review). {why}",
            "Visual / page / report filter, or a measure used as a filter.", "VISUAL_MAPPING")


class TableauActionRule(Rule):
    rule_id = "tableau-action-to-interaction-v1"

    def matches(self, item):
        return item.type == "action" and _sub(item).startswith("Tableau Action")

    def propose(self, item):
        return RuleProposal(
            self.rule_id, "AMBER", compute_confidence(item, 66),
            "Dashboard action (requires review). Filter and highlight actions map to Power BI cross-filtering "
            "and cross-highlighting between visuals; URL actions map to a web-URL column; "
            "drill-through needs a drill-through page. The behaviour cannot be proven automatically.",
            "Visual interactions (cross-filter / highlight), drill-through page or URL column.", "VISUAL_MAPPING")


class TableauGroupBinSetRule(Rule):
    rule_id = "tableau-group-bin-set-review-v1"

    def matches(self, item):
        return item.type == "calculation" and _sub(item) in ("Tableau Group", "Tableau Bin", "Tableau Set")

    def propose(self, item):
        what = _sub(item)[len("Tableau "):]
        hint = {"Group": "a calculated column with SWITCH(), or a Power BI group",
                "Bin": "a calculated column with FLOOR() / a Power BI bin group",
                "Set": "a calculated column or measure that tests membership"}[what]
        return RuleProposal(
            self.rule_id, "AMBER", compute_confidence(item, 70),
            f"Tableau {what.lower()} (requires review). It is not a formula, so it is not translated "
            f"automatically; recreate it as {hint} and confirm the members / size.",
            hint[0].upper() + hint[1:] + ".", "DAX_MEASURE_MAPPING")


class TableauConnectionRule(Rule):
    rule_id = "tableau-connection-to-source-v1"

    def matches(self, item):
        return item.type == "data_connection" and _sub(item).startswith("Tableau Connection")

    def propose(self, item):
        note = item.notes or ""
        live = note.startswith("Live")
        return RuleProposal(
            self.rule_id, "AMBER", compute_confidence(item, 70 if live else 78),
            ("Live database connection: the server, database and credentials must be re-created in Power BI, "
             "and Import vs DirectQuery chosen (Tableau calculations push down differently)."
             if live else
             "File / extract connection: the data comes from the workbook package (.twbx) or the configured "
             "data folder; for production, point Power BI at the real source."),
            "Power Query source (connector + credentials) or an imported table.", "AUTO_TRANSPILE")


def build_tableau_rules() -> list[Rule]:
    return [
        TableauDataSourceRule(), TableauAggregateRule(), TableauRowLevelRule(),
        TableauParameterDrivenRule(), TableauLodFixedRule(), TableauLodIncludeRule(),
        TableauLodExcludeRule(), TableauTableCalcRule(), TableauCustomSqlRule(),
        TableauParameterRule(), TableauWorksheetRule(), TableauDashboardRule(),
        TableauColumnRule(), TableauJoinRule(), TableauRelationshipRule(), TableauFilterRule(), TableauActionRule(),
        TableauGroupBinSetRule(), TableauConnectionRule(),
    ]
