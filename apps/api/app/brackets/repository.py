"""Queries on the ``brackets`` domain's own tables: rule sets and their child rows."""

from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.brackets.models import (
    BracketCategoryCard,
    BracketComboPolicy,
    BracketConstraint,
    BracketRuleSet,
)


async def get_rule_set(
    session: AsyncSession, rule_set_id: UUID, *, for_update: bool = False
) -> BracketRuleSet | None:
    """Load a rule set without its children; ``for_update`` locks the row (``FOR UPDATE``)."""
    statement = select(BracketRuleSet).where(BracketRuleSet.id == rule_set_id)
    if for_update:
        # populate_existing: the lock must also refresh a stale identity-map copy of ``status``.
        statement = statement.with_for_update().execution_options(populate_existing=True)
    return (await session.execute(statement)).scalar_one_or_none()


async def get_rule_set_with_children(
    session: AsyncSession, rule_set_id: UUID
) -> BracketRuleSet | None:
    """Load a rule set with its card lists, constraints and combo policies."""
    statement = (
        select(BracketRuleSet)
        .where(BracketRuleSet.id == rule_set_id)
        .options(
            selectinload(BracketRuleSet.category_cards),
            selectinload(BracketRuleSet.constraints),
            selectinload(BracketRuleSet.combo_policies),
        )
        .execution_options(populate_existing=True)
    )
    return (await session.execute(statement)).scalar_one_or_none()


async def get_rule_set_by_version(
    session: AsyncSession, version_label: str
) -> BracketRuleSet | None:
    """Load a rule set by its unique version label."""
    statement = select(BracketRuleSet).where(BracketRuleSet.version_label == version_label)
    return (await session.execute(statement)).scalar_one_or_none()


async def existing_category_cards(
    session: AsyncSession, rule_set_id: UUID, category: str
) -> set[UUID]:
    """The ``oracle_id`` values already listed in one category of a rule set."""
    statement = select(BracketCategoryCard.oracle_id).where(
        BracketCategoryCard.rule_set_id == rule_set_id, BracketCategoryCard.category == category
    )
    return set((await session.execute(statement)).scalars())


async def delete_category_cards(
    session: AsyncSession, rule_set_id: UUID, category: str, oracle_ids: set[UUID]
) -> int:
    """Delete the given cards from a category list; returns how many rows were removed."""
    result = await session.execute(
        delete(BracketCategoryCard).where(
            BracketCategoryCard.rule_set_id == rule_set_id,
            BracketCategoryCard.category == category,
            BracketCategoryCard.oracle_id.in_(oracle_ids),
        )
    )
    return int(result.rowcount)  # type: ignore[attr-defined]


async def get_constraint(
    session: AsyncSession, rule_set_id: UUID, bracket: int, category: str
) -> BracketConstraint | None:
    """Load the constraint of one bracket and category."""
    statement = select(BracketConstraint).where(
        BracketConstraint.rule_set_id == rule_set_id,
        BracketConstraint.bracket == bracket,
        BracketConstraint.category == category,
    )
    return (await session.execute(statement)).scalar_one_or_none()


async def get_combo_policy(
    session: AsyncSession, rule_set_id: UUID, bracket: int
) -> BracketComboPolicy | None:
    """Load the combo policy of one bracket."""
    statement = select(BracketComboPolicy).where(
        BracketComboPolicy.rule_set_id == rule_set_id, BracketComboPolicy.bracket == bracket
    )
    return (await session.execute(statement)).scalar_one_or_none()
