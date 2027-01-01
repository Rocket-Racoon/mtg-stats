"""Create and edit bracket rule sets, with the immutability guard of published ones (S-5.1.1).

Every function takes the caller's session, flushes and never commits. Every write to a rule set or
to one of its child rows first locks the rule set row and refuses a published one with
``RuleSetPublishedError``: a correction means a new version. Publishing itself is S-5.1.4.
"""

from collections.abc import Collection
from datetime import date
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.brackets import repository
from app.brackets.models import (
    BRACKETS,
    BracketCategoryCard,
    BracketComboPolicy,
    BracketConstraint,
    BracketRuleSet,
    Enforcement,
    RuleCategory,
    RuleSetStatus,
)
from app.core.errors import DomainError, NotFoundError


class RuleSetPublishedError(DomainError):
    """A published rule set, or one of its child rows, was asked to change."""

    code = "rule_set_published"
    status_code = 409
    default_message = "A published rule set cannot be changed; create a new version."


class RuleSetInvalidError(DomainError):
    """A rule-set value is outside what the model allows (bracket, category, enforcement...)."""

    code = "rule_set_invalid"
    status_code = 422
    default_message = "The rule set value is not valid."


class RuleSetVersionTakenError(DomainError):
    """Another rule set already has this version label."""

    code = "rule_set_version_taken"
    status_code = 409
    default_message = "A rule set with this version label already exists."


def _check_bracket(bracket: int) -> None:
    if bracket not in BRACKETS:
        raise RuleSetInvalidError(f"Bracket must be 1 to 5, got {bracket}.")


def _check_category(category: str) -> str:
    try:
        return RuleCategory(category).value
    except ValueError:
        raise RuleSetInvalidError(f"Unknown category {category!r}.") from None


async def _lock_draft(session: AsyncSession, rule_set_id: UUID) -> BracketRuleSet:
    """Lock the rule set row and return it, or refuse when it is missing or published."""
    rule_set = await repository.get_rule_set(session, rule_set_id, for_update=True)
    if rule_set is None:
        raise NotFoundError("Rule set not found.")
    if rule_set.status != RuleSetStatus.DRAFT.value:
        raise RuleSetPublishedError(details={"rule_set_id": str(rule_set_id)})
    return rule_set


async def get_rule_set(session: AsyncSession, rule_set_id: UUID) -> BracketRuleSet | None:
    """A rule set with its card lists, constraints and combo policies loaded, or None."""
    return await repository.get_rule_set_with_children(session, rule_set_id)


async def create_rule_set(
    session: AsyncSession,
    *,
    version_label: str,
    effective_date: date,
    retrieved_on: date,
    assumed_bracket: int,
    source_url: str = "",
    notes: str = "",
) -> BracketRuleSet:
    """Create a rule set as a ``draft``."""
    _check_bracket(assumed_bracket)
    if not version_label.strip():
        raise RuleSetInvalidError("The version label cannot be empty.")
    if await repository.get_rule_set_by_version(session, version_label) is not None:
        raise RuleSetVersionTakenError(details={"version_label": version_label})
    rule_set = BracketRuleSet(
        version_label=version_label,
        effective_date=effective_date,
        retrieved_on=retrieved_on,
        assumed_bracket=assumed_bracket,
        source_url=source_url,
        notes=notes,
        status=RuleSetStatus.DRAFT.value,
    )
    session.add(rule_set)
    await session.flush()
    return rule_set


async def update_rule_set(
    session: AsyncSession,
    rule_set_id: UUID,
    *,
    effective_date: date | None = None,
    retrieved_on: date | None = None,
    assumed_bracket: int | None = None,
    source_url: str | None = None,
    notes: str | None = None,
) -> BracketRuleSet:
    """Change the metadata of a draft; fields left as None keep their value."""
    rule_set = await _lock_draft(session, rule_set_id)
    if assumed_bracket is not None:
        _check_bracket(assumed_bracket)
        rule_set.assumed_bracket = assumed_bracket
    if effective_date is not None:
        rule_set.effective_date = effective_date
    if retrieved_on is not None:
        rule_set.retrieved_on = retrieved_on
    if source_url is not None:
        rule_set.source_url = source_url
    if notes is not None:
        rule_set.notes = notes
    await session.flush()
    return rule_set


async def delete_rule_set(session: AsyncSession, rule_set_id: UUID) -> None:
    """Delete a draft with all its child rows; a published set is never deleted."""
    rule_set = await _lock_draft(session, rule_set_id)
    await session.delete(rule_set)
    await session.flush()


async def add_category_cards(
    session: AsyncSession, rule_set_id: UUID, category: str, oracle_ids: Collection[UUID]
) -> int:
    """Add cards to a category list of a draft; cards already listed are skipped.

    Returns how many were added.
    """
    category = _check_category(category)
    await _lock_draft(session, rule_set_id)
    new_ids = set(oracle_ids) - await repository.existing_category_cards(
        session, rule_set_id, category
    )
    session.add_all(
        BracketCategoryCard(rule_set_id=rule_set_id, category=category, oracle_id=oracle_id)
        for oracle_id in sorted(new_ids)
    )
    await session.flush()
    return len(new_ids)


async def remove_category_cards(
    session: AsyncSession, rule_set_id: UUID, category: str, oracle_ids: Collection[UUID]
) -> int:
    """Remove cards from a category list of a draft; returns how many were removed."""
    category = _check_category(category)
    await _lock_draft(session, rule_set_id)
    if not oracle_ids:
        return 0
    return await repository.delete_category_cards(session, rule_set_id, category, set(oracle_ids))


async def set_constraint(
    session: AsyncSession,
    rule_set_id: UUID,
    *,
    bracket: int,
    category: str,
    allowed: bool,
    max_count: int | None = None,
    enforcement: str = Enforcement.HARD.value,
) -> BracketConstraint:
    """Create or replace the constraint of one bracket and category on a draft."""
    _check_bracket(bracket)
    category = _check_category(category)
    try:
        enforcement = Enforcement(enforcement).value
    except ValueError:
        raise RuleSetInvalidError(f"Unknown enforcement {enforcement!r}.") from None
    if max_count is not None and max_count < 0:
        raise RuleSetInvalidError("max_count cannot be negative.")
    await _lock_draft(session, rule_set_id)
    constraint = await repository.get_constraint(session, rule_set_id, bracket, category)
    if constraint is None:
        constraint = BracketConstraint(
            rule_set_id=rule_set_id, bracket=bracket, category=category, allowed=allowed
        )
        session.add(constraint)
    constraint.allowed = allowed
    constraint.max_count = max_count
    constraint.enforcement = enforcement
    await session.flush()
    return constraint


async def set_combo_policy(
    session: AsyncSession,
    rule_set_id: UUID,
    *,
    bracket: int,
    combo_card_count: int,
    combo_result_tags: Collection[str] = (),
    intent_dependent: bool = False,
    description: str = "",
) -> BracketComboPolicy:
    """Create or replace the combo policy of one bracket on a draft."""
    _check_bracket(bracket)
    if combo_card_count < 1:
        raise RuleSetInvalidError("combo_card_count must be at least 1.")
    await _lock_draft(session, rule_set_id)
    policy = await repository.get_combo_policy(session, rule_set_id, bracket)
    if policy is None:
        policy = BracketComboPolicy(
            rule_set_id=rule_set_id, bracket=bracket, combo_card_count=combo_card_count
        )
        session.add(policy)
    policy.combo_card_count = combo_card_count
    policy.combo_result_tags = sorted(set(combo_result_tags))
    policy.intent_dependent = intent_dependent
    policy.description = description
    await session.flush()
    return policy
