from abc import ABC, abstractmethod
from typing import Optional
from app.models import InventoryItem, AssessmentTier, ProposedAction


class RuleProposal:
    def __init__(
        self,
        rule_id: str,
        tier: AssessmentTier,
        base_confidence: int,
        reason: str,
        power_bi_equivalent: str,
        proposed_action: ProposedAction,
        is_blocker: bool = False,
        blocker_details: Optional[str] = None,
    ):
        self.rule_id = rule_id
        self.tier = tier
        self.base_confidence = base_confidence
        self.reason = reason
        self.power_bi_equivalent = power_bi_equivalent
        self.proposed_action = proposed_action
        self.is_blocker = is_blocker
        self.blocker_details = blocker_details


class Rule(ABC):
    rule_id: str

    @abstractmethod
    def matches(self, item: InventoryItem) -> bool:
        raise NotImplementedError

    @abstractmethod
    def propose(self, item: InventoryItem) -> RuleProposal:
        raise NotImplementedError


_RISK_PENALTY_PHRASES = {
    "cannot directly auto-transpile": 25,
    "requires review": 15,
    "unresolved": 20,
    "ambiguous": 15,
}


def compute_confidence(item: InventoryItem, base_confidence: int) -> int:
    score = base_confidence
    haystack = " ".join(filter(None, [item.notes, item.expressionOrCode])).lower()
    for phrase, penalty in _RISK_PENALTY_PHRASES.items():
        if phrase in haystack:
            score -= penalty
    if item.complexityScore >= 8:
        score -= 10
    elif item.complexityScore >= 6:
        score -= 5
    return max(0, min(100, score))


class RuleEngine:
    def __init__(self, rules: list[Rule]):
        self._rules = rules

    def classify(self, item: InventoryItem) -> tuple[Rule | None, RuleProposal]:
        for rule in self._rules:
            if rule.matches(item):
                return rule, rule.propose(item)
        fallback = RuleProposal(
            rule_id="fallback-unmatched",
            tier="RED",
            base_confidence=0,
            reason="No translation rule matched this object's pattern. Classified UNSUPPORTED_SEMANTICS pending an engineering route.",
            power_bi_equivalent="No proposed mapping - requires manual rule authoring.",
            proposed_action="MANUAL_REDESIGN",
            is_blocker=True,
            blocker_details="Object does not match any entry in the versioned rule catalog.",
        )
        return None, fallback