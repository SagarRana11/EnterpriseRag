"""Policy engine (FR-PII-01 to FR-PII-04). Pure: rules in, decision out."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from app.modules.privacy.schemas import Action, Label, Level, Rule

# D-0217: at least partial masking, whatever a lower level says.
LOCKED: dict[str, Action] = dict.fromkeys(
    (
        "CREDIT_CARD",
        "IBAN_CODE",
        "IN_AADHAAR",
        "IN_PAN",
        "IN_UPI_ID",
        "MEDICAL_LICENSE",
        "UK_NHS",
        "US_BANK_NUMBER",
        "US_DRIVER_LICENSE",
        "US_ITIN",
        "US_PASSPORT",
        "US_SSN",
    ),
    Action.PARTIAL,
)
# Every type detection can report; a test pins it to the redactor.
ENTITIES: tuple[str, ...] = tuple(
    sorted({*LOCKED, "CRYPTO", "EMAIL_ADDRESS", "IN_IFSC", "IP_ADDRESS", "PERSON", "PHONE_NUMBER"})
)
# FR-PII-06: a name has no partial form, and half an IP address still points at a network.
NO_PARTIAL = frozenset({"PERSON", "IP_ADDRESS"})
# FR-PII-03: masked as before policies existed.
PLATFORM_RULES: tuple[Rule, ...] = tuple(Rule(entity=e, action=Action.TAG) for e in ENTITIES)


class InvalidPolicy(ValueError):
    """The message names types and levels only."""


@dataclass(frozen=True)
class Decision:
    action: Action
    level: Level


@dataclass(frozen=True)
class PolicySet:
    platform: Sequence[Rule] = PLATFORM_RULES
    locks: Mapping[str, Action] = field(default_factory=lambda: LOCKED)
    organisation: Sequence[Rule] = ()
    category: Sequence[Rule] = ()

    def decide(self, entity: str, label: Label) -> Decision:
        """FR-PII-02: the most specific level decides; the lock can only make it stricter."""
        for level, rules in (
            (Level.CATEGORY, self.category),
            (Level.ORGANISATION, self.organisation),
            (Level.PLATFORM, self.platform),
        ):
            action = _match(rules, entity, label)
            if action is not None:
                return self._locked(entity, Decision(action, level))
        return self._locked(entity, Decision(Action.TAG, Level.PLATFORM))  # the strict side

    def excepted(self, entity: str, label: Label, exceptions: Sequence[Rule]) -> Decision | None:
        """BR-PII-06: an accepted exception covers exactly one type and label."""
        for rule in exceptions:
            if (rule.entity, rule.label) == (entity, label):
                return self._locked(entity, Decision(rule.action, Level.EXCEPTION))
        return None

    def strictest(self, entity: str) -> Decision:
        """FR-PII-11: what an uncertain detection gets."""
        return max((self.decide(entity, x) for x in Label), key=lambda d: d.action.strictness)

    def _locked(self, entity: str, found: Decision) -> Decision:
        lock = self.locks.get(entity)
        if lock is not None and found.action.strictness < lock.strictness:
            return Decision(lock, Level.PLATFORM)
        return found

    def label_matters(self, entity: str) -> bool:
        return len({self.decide(entity, label).action for label in Label}) > 1

    def is_locked(self, entity: str) -> bool:
        return entity in self.locks

    def allows(self, entity: str, action: Action) -> bool:
        lock = self.locks.get(entity)
        return lock is None or action.strictness >= lock.strictness


def _match(rules: Sequence[Rule], entity: str, label: Label) -> Action | None:
    any_label = None
    for rule in rules:
        if rule.entity != entity:
            continue
        if rule.label == label:
            return rule.action
        if rule.label is None:
            any_label = rule.action
    return any_label


def check_rules(rules: Sequence[Rule], locks: Mapping[str, Action], *, platform: bool) -> None:
    """FR-PII-04: refuses what could not mean what its author thinks."""
    seen: set[tuple[str, Label | None]] = set()
    for rule in rules:
        if rule.entity not in ENTITIES:
            raise InvalidPolicy(f"unknown type {rule.entity[:64]!r}")
        if (rule.entity, rule.label) in seen:
            raise InvalidPolicy(f"two rules for {rule.entity} and the same label")
        seen.add((rule.entity, rule.label))
        if rule.action == Action.PARTIAL and rule.entity in NO_PARTIAL:
            raise InvalidPolicy(f"{rule.entity} has no partial form")
        lock = locks.get(rule.entity)
        if lock is not None and rule.action.strictness < lock.strictness:
            raise InvalidPolicy(f"{rule.entity} is locked at {lock.value} or stricter")
    if platform:
        missing = set(ENTITIES) - {r.entity for r in rules if r.label is None}
        if missing:
            raise InvalidPolicy(f"the platform needs a rule for {', '.join(sorted(missing))}")
        for entity, action in locks.items():
            if entity not in ENTITIES:
                raise InvalidPolicy(f"unknown type {entity[:64]!r}")
            if action == Action.KEEP:
                raise InvalidPolicy(f"a lock on {entity} at keep does nothing; remove it")
            if action == Action.PARTIAL and entity in NO_PARTIAL:
                raise InvalidPolicy(f"{entity} has no partial form")


def changed_types(old: PolicySet, new: PolicySet) -> set[str]:
    """FR-PII-26: types that some label would now treat differently."""
    return {
        e
        for e in ENTITIES
        if any(old.decide(e, x).action != new.decide(e, x).action for x in Label)
    }


def newly_locked(old: PolicySet, new: PolicySet) -> set[str]:
    """Locked now, or locked more strictly. The actions may be the same, but exceptions and
    corrections made before do not hold any more (BR-PII-02, BR-PII-06)."""
    before = {e: a.strictness for e, a in old.locks.items()}
    return {e for e, a in new.locks.items() if a.strictness > before.get(e, -1)}
