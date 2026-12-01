from app.rules.base import Rule, RuleProposal, compute_confidence
from app.models import InventoryItem
from app.rules.tableau_catalog import build_tableau_rules


class DirectTableRule(Rule):
    rule_id = "direct-table-passthrough-v1"

    def matches(self, item: InventoryItem) -> bool:
        return item.type == "table"

    def propose(self, item: InventoryItem) -> RuleProposal:
        confidence = compute_confidence(item, base_confidence=97)
        return RuleProposal(
            rule_id=self.rule_id,
            tier="GREEN",
            base_confidence=confidence,
            reason=f"'{item.name}' is a standard source table with a conventional connector. Maps directly to a Power Query source table.",
            power_bi_equivalent=f"Power Query M source table bound to {item.subType or 'the registered connector'}.",
            proposed_action="AUTO_TRANSPILE",
        )


class ColumnPassthroughRule(Rule):
    rule_id = "column-schema-passthrough-v1"

    def matches(self, item: InventoryItem) -> bool:
        return item.type == "column"

    def propose(self, item: InventoryItem) -> RuleProposal:
        confidence = compute_confidence(item, base_confidence=96)
        return RuleProposal(
            rule_id=self.rule_id,
            tier="GREEN",
            base_confidence=confidence,
            reason="Standard schema column. Carries through as a native model column with the same data type.",
            power_bi_equivalent="Semantic model column (TMDL), type-mapped from source.",
            proposed_action="AUTO_TRANSPILE",
        )


class RelationshipRule(Rule):
    rule_id = "relationship-star-schema-review-v1"

    def matches(self, item: InventoryItem) -> bool:
        return item.type == "relationship"

    def propose(self, item: InventoryItem) -> RuleProposal:
        confidence = compute_confidence(item, base_confidence=70)
        return RuleProposal(
            rule_id=self.rule_id,
            tier="AMBER",
            base_confidence=confidence,
            reason="Spotfire relations propagate filtering without requiring a strict dimensional design and can form cycles or many-to-many paths. Must be reviewed and remodeled into an unambiguous Power BI relationship before generation.",
            power_bi_equivalent="Model relationship (single-direction filter propagation, explicit cardinality).",
            proposed_action="DAX_MEASURE_MAPPING",
        )


class OverAllPreviousRule(Rule):
    rule_id = "over-allprevious-cumulative-v1"

    def matches(self, item: InventoryItem) -> bool:
        expr = (item.expressionOrCode or "")
        return (
            item.type == "calculation"
            and "OVER" in expr
            and "AllPrevious" in expr
            and "Intersect" not in expr
        )

    def propose(self, item: InventoryItem) -> RuleProposal:
        confidence = compute_confidence(item, base_confidence=95)
        return RuleProposal(
            rule_id=self.rule_id,
            tier="GREEN",
            base_confidence=confidence,
            reason="Spotfire OVER(AllPrevious(...)) is a standard running-cumulative pattern. Maps directly to a DAX CALCULATE + FILTER(ALL(...)) running total.",
            power_bi_equivalent="DAX Measure: CALCULATE(SUM([column]), FILTER(ALL([table][dateColumn]), [table][dateColumn] <= MAX([table][dateColumn])))",
            proposed_action="AUTO_TRANSPILE",
        )


class OverIntersectRule(Rule):
    rule_id = "over-intersect-crosslookup-v1"

    def matches(self, item: InventoryItem) -> bool:
        expr = (item.expressionOrCode or "")
        return item.type == "calculation" and "Intersect" in expr

    def propose(self, item: InventoryItem) -> RuleProposal:
        confidence = compute_confidence(item, base_confidence=78)
        return RuleProposal(
            rule_id=self.rule_id,
            tier="AMBER",
            base_confidence=confidence,
            reason="Spotfire Intersect(...) navigates a cross-table relationship without a physical foreign key. Requires a DAX LOOKUPVALUE / relationship-based measure, reviewed against the source fixture.",
            power_bi_equivalent="DAX Measure: SUMX(table, VAR _rate = CALCULATE(SELECTEDVALUE(rates[Rate]), FILTER(ALL(rates), rates[key] = table[key])) RETURN table[value] * COALESCE(_rate, 1.0))",
            proposed_action="DAX_MEASURE_MAPPING",
        )


class GenericCalculationRule(Rule):
    rule_id = "generic-calculation-review-v1"

    def matches(self, item: InventoryItem) -> bool:
        return item.type == "calculation"

    def propose(self, item: InventoryItem) -> RuleProposal:
        confidence = compute_confidence(item, base_confidence=82)
        return RuleProposal(
            rule_id=self.rule_id,
            tier="AMBER",
            base_confidence=confidence,
            reason=f"'{item.subType or 'Calculation'}' has no matched narrow-case rule yet. Grain, null policy and aggregation context must be confirmed before generating DAX.",
            power_bi_equivalent="DAX measure or calculated column — exact form pending grain/context confirmation.",
            proposed_action="DAX_MEASURE_MAPPING",
        )


class IronPythonMutationRule(Rule):
    rule_id = "ironpython-row-mutation-blocker-v1"

    def matches(self, item: InventoryItem) -> bool:
        return item.type == "script" and "IronPython" in (item.subType or "")

    def propose(self, item: InventoryItem) -> RuleProposal:
        confidence = compute_confidence(item, base_confidence=35)
        mutates_memory = (
            "setcurrentvalue" in (item.expressionOrCode or "").lower()
            or "mutat" in (item.notes or "").lower()
        )

        if mutates_memory:
            return RuleProposal(
                rule_id=self.rule_id,
                tier="RED",
                base_confidence=confidence,
                reason="IronPython script directly mutates in-memory table row values on a button trigger. Power BI has no imperative in-memory row mutator.",
                power_bi_equivalent="Power BI What-If Parameter (GENERATESERIES) driving a dynamic DAX measure.",
                proposed_action="MANUAL_REDESIGN",
                is_blocker=True,
                blocker_details="Requires architectural sign-off to replace the IronPython trigger with a What-If parameter.",
            )

        return RuleProposal(
            rule_id=self.rule_id,
            tier="AMBER",
            base_confidence=confidence,
            reason="IronPython script performs navigation or property-only actions. Should port to native buttons/bookmarks, pending review.",
            power_bi_equivalent="Power BI bookmark + button navigation, or a slicer/parameter binding.",
            proposed_action="MANUAL_REDESIGN",
        )


class GenericScriptRule(Rule):
    rule_id = "generic-script-review-v1"

    def matches(self, item: InventoryItem) -> bool:
        return item.type == "script"

    def propose(self, item: InventoryItem) -> RuleProposal:
        confidence = compute_confidence(item, base_confidence=40)
        return RuleProposal(
            rule_id=self.rule_id,
            tier="RED",
            base_confidence=confidence,
            reason="Script object with no matched safe-translation pattern. Must be read and classified by intent before any target route is proposed.",
            power_bi_equivalent="No proposed mapping — requires manual triage of script intent.",
            proposed_action="MANUAL_REDESIGN",
            is_blocker=True,
            blocker_details="Unclassified script — requires engineering review before certification.",
        )


class HeatmapVisualRule(Rule):
    rule_id = "heatmap-to-matrix-v1"

    def matches(self, item: InventoryItem) -> bool:
        return item.type == "visual" and "Heatmap" in (item.subType or "")

    def propose(self, item: InventoryItem) -> RuleProposal:
        confidence = compute_confidence(item, base_confidence=84)
        return RuleProposal(
            rule_id=self.rule_id,
            tier="AMBER",
            base_confidence=confidence,
            reason="Native Spotfire heatmap maps to a Power BI Matrix visual with conditional background-color formatting, but colour-scale break points must be manually re-verified.",
            power_bi_equivalent="Power BI Matrix visual with conditional formatting (colour scale by measure).",
            proposed_action="DAX_MEASURE_MAPPING",
        )


class GenericVisualRule(Rule):
    rule_id = "generic-visual-review-v1"

    def matches(self, item: InventoryItem) -> bool:
        return item.type == "visual"

    def propose(self, item: InventoryItem) -> RuleProposal:
        confidence = compute_confidence(item, base_confidence=75)
        return RuleProposal(
            rule_id=self.rule_id,
            tier="AMBER",
            base_confidence=confidence,
            reason=f"'{item.subType or 'Visual'}' has no dedicated translation rule yet. Needs a qualified Power BI visual template match.",
            power_bi_equivalent="Closest native Power BI visual — pending template confirmation.",
            proposed_action="VISUAL_MAPPING",
        )


class ParameterSliderRule(Rule):
    rule_id = "docproperty-to-whatif-v1"

    def matches(self, item: InventoryItem) -> bool:
        return item.type == "parameter"

    def propose(self, item: InventoryItem) -> RuleProposal:
        confidence = compute_confidence(item, base_confidence=95)
        return RuleProposal(
            rule_id=self.rule_id,
            tier="GREEN",
            base_confidence=confidence,
            reason="Standard numeric-range document property maps cleanly to a Power BI What-If parameter table.",
            power_bi_equivalent="What-If Parameter: GENERATESERIES(-500, 500, 25)",
            proposed_action="AUTO_TRANSPILE",
        )


class FilterSchemeRule(Rule):
    rule_id = "filter-scheme-to-slicer-v1"

    def matches(self, item: InventoryItem) -> bool:
        return item.type in {"filter", "filter_scheme"}

    def propose(self, item: InventoryItem) -> RuleProposal:
        confidence = compute_confidence(item, base_confidence=88)
        return RuleProposal(
            rule_id=self.rule_id,
            tier="GREEN",
            base_confidence=confidence,
            reason="Spotfire filtering configuration maps to a Power BI slicer or filter-pane entry using the equivalent column/filter context.",
            power_bi_equivalent="Power BI slicer or filter-pane configuration bound to the equivalent column.",
            proposed_action="AUTO_TRANSPILE",
        )


class MarkingRule(Rule):
    rule_id = "marking-no-route-blocker-v1"

    def matches(self, item: InventoryItem) -> bool:
        return item.type == "marking"

    def propose(self, item: InventoryItem) -> RuleProposal:
        confidence = compute_confidence(item, base_confidence=20)
        return RuleProposal(
            rule_id=self.rule_id,
            tier="RED",
            base_confidence=confidence,
            reason="Spotfire marking is a named, persistent selection usable as an expression/query input. Power BI's cross-highlighting is anonymous and transient — there is no direct equivalent.",
            power_bi_equivalent="Redesign as a filtered view or drillthrough page — no 1:1 mapping exists.",
            proposed_action="MANUAL_REDESIGN",
            is_blocker=True,
            blocker_details="Marking-dependent behaviour requires a redesign decision before generation.",
        )


class PropertyRule(Rule):
    rule_id = "document-property-to-parameter-v1"

    def matches(self, item: InventoryItem) -> bool:
        return item.type == "property"

    def propose(self, item: InventoryItem) -> RuleProposal:
        confidence = compute_confidence(item, base_confidence=90)
        return RuleProposal(
            rule_id=self.rule_id,
            tier="GREEN",
            base_confidence=confidence,
            reason="Value-carrying document property maps to a Power BI parameter or disconnected table read via SELECTEDVALUE.",
            power_bi_equivalent="What-if parameter or field parameter.",
            proposed_action="AUTO_TRANSPILE",
        )


class ActionRule(Rule):
    rule_id = "action-control-review-v1"

    def matches(self, item: InventoryItem) -> bool:
        return item.type == "action"

    def propose(self, item: InventoryItem) -> RuleProposal:
        confidence = compute_confidence(item, base_confidence=65)
        return RuleProposal(
            rule_id=self.rule_id,
            tier="AMBER",
            base_confidence=confidence,
            reason="Action control's underlying behaviour must be classified (navigation vs. data mutation) before a target route can be proposed.",
            power_bi_equivalent="Button + bookmark navigation, or a translytical task flow — depends on action intent.",
            proposed_action="DAX_MEASURE_MAPPING",
        )


class InformationLinkRule(Rule):
    rule_id = "information-link-to-powerquery-v1"

    def matches(self, item: InventoryItem) -> bool:
        return item.type == "information_link"

    def propose(self, item: InventoryItem) -> RuleProposal:
        confidence = compute_confidence(item, base_confidence=72)
        return RuleProposal(
            rule_id=self.rule_id,
            tier="AMBER",
            base_confidence=confidence,
            reason="Information Link's prompts/parameters must be resolved from Spotfire Server metadata (not the DXP alone) before mapping to Power Query.",
            power_bi_equivalent="Power Query M query, or RLS role if the link personalizes data per user.",
            proposed_action="DAX_MEASURE_MAPPING",
        )


class DataConnectionRule(Rule):
    rule_id = "data-connection-passthrough-v1"

    def matches(self, item: InventoryItem) -> bool:
        return item.type == "data_connection"

    def propose(self, item: InventoryItem) -> RuleProposal:
        confidence = compute_confidence(item, base_confidence=90)
        return RuleProposal(
            rule_id=self.rule_id,
            tier="GREEN",
            base_confidence=confidence,
            reason="Standard data connector with a known Power Query equivalent connector class.",
            power_bi_equivalent="Power Query connector matching the source system.",
            proposed_action="AUTO_TRANSPILE",
        )


class DataFunctionRule(Rule):
    rule_id = "data-function-review-v1"

    def matches(self, item: InventoryItem) -> bool:
        return item.type == "function"

    def propose(self, item: InventoryItem) -> RuleProposal:
        confidence = compute_confidence(item, base_confidence=55)
        return RuleProposal(
            rule_id=self.rule_id,
            tier="AMBER",
            base_confidence=confidence,
            reason="Data function (TERR/R/Python) must be classified by weight (trivial/moderate/heavy) before a route is proposed.",
            power_bi_equivalent="DAX measure (trivial), Python/R visual (moderate), or upstream Fabric notebook (heavy) — pending triage.",
            proposed_action="MANUAL_REDESIGN",
        )


def build_default_rule_catalog() -> list[Rule]:
    return [
        *build_tableau_rules(),   # Tableau subtypes first; Spotfire objects never match these
        OverIntersectRule(),
        OverAllPreviousRule(),
        GenericCalculationRule(),
        IronPythonMutationRule(),
        GenericScriptRule(),
        HeatmapVisualRule(),
        GenericVisualRule(),
        ParameterSliderRule(),
        FilterSchemeRule(),
        MarkingRule(),
        PropertyRule(),
        ActionRule(),
        InformationLinkRule(),
        DataConnectionRule(),
        DataFunctionRule(),
        RelationshipRule(),
        ColumnPassthroughRule(),
        DirectTableRule(),
    ]