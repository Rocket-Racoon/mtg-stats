"""Rule-set model and service (S-5.1.1): storage, validation and the immutability guard."""

from datetime import date
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.brackets import services as brackets
from app.brackets.models import (
    BracketCategoryCard,
    BracketComboPolicy,
    BracketConstraint,
    BracketRuleSet,
    RuleCategory,
)
from app.core.db import AppSession
from app.core.errors import NotFoundError
from tests.factories import (
    CardFactory,
    PublishedRuleSetFactory,
    RuleSetFactory,
    create,
    create_batch,
    create_synthetic_rule_set,
)

pytestmark = pytest.mark.usefixtures("app_schema")


async def _count(session: AppSession, model: type) -> int:
    return (await session.execute(select(func.count()).select_from(model))).scalar_one()


async def test_a_rule_set_stores_its_metadata_and_defaults_to_draft(db_session: AppSession) -> None:
    rule_set = await brackets.create_rule_set(
        db_session,
        version_label="2026-02",
        effective_date=date(2026, 2, 9),
        retrieved_on=date(2026, 2, 10),
        assumed_bracket=2,
        source_url="https://example.com/b",
        notes="n",
    )
    assert (rule_set.status, rule_set.published_at) == ("draft", None)
    assert (rule_set.source_url, rule_set.notes, rule_set.assumed_bracket) == (
        "https://example.com/b",
        "n",
        2,
    )
    assert (rule_set.effective_date, rule_set.retrieved_on) == (date(2026, 2, 9), date(2026, 2, 10))


async def test_a_synthetic_rule_set_holds_lists_constraints_and_combo_policies(
    db_session: AppSession,
) -> None:
    rule_set = await create_synthetic_rule_set(db_session, cards_per_category=3)
    loaded = await brackets.get_rule_set(db_session, rule_set.id)
    assert loaded is not None
    assert len(loaded.category_cards) == 3 * len(RuleCategory)
    assert len(loaded.constraints) == 5 * len(RuleCategory)
    assert sorted(p.bracket for p in loaded.combo_policies) == [1, 2, 3, 4, 5]
    assert any(c.max_count is None for c in loaded.constraints)  # null means no limit
    assert {p.bracket for p in loaded.combo_policies if p.intent_dependent} == {1, 2}


async def test_the_metadata_is_reloaded_as_stored(db_session: AppSession) -> None:
    rule_set_id = (
        await brackets.create_rule_set(
            db_session,
            version_label="2026-02",
            effective_date=date(2026, 2, 9),
            retrieved_on=date(2026, 2, 10),
            assumed_bracket=4,
            source_url="https://example.com/b",
            notes="n",
        )
    ).id
    db_session.expire_all()
    loaded = await brackets.get_rule_set(db_session, rule_set_id)
    assert loaded is not None
    assert loaded.version_label == "2026-02"
    assert loaded.effective_date == date(2026, 2, 9)
    assert loaded.retrieved_on == date(2026, 2, 10)
    assert loaded.source_url == "https://example.com/b"
    assert (loaded.status, loaded.published_at) == ("draft", None)
    assert (loaded.notes, loaded.assumed_bracket) == ("n", 4)


async def test_card_lists_constraints_and_combo_policies_are_reloaded_as_stored(
    db_session: AppSession,
) -> None:
    rule_set_id = (await create(db_session, RuleSetFactory, assumed_bracket=3)).id
    cards = await create_batch(db_session, CardFactory, len(RuleCategory))
    listed = {(c.value, card.oracle_id) for c, card in zip(RuleCategory, cards, strict=True)}
    for category, oracle_id in listed:
        await brackets.add_category_cards(db_session, rule_set_id, category, [oracle_id])
    # The second write of the same bracket and category flips ``allowed``.
    await brackets.set_constraint(
        db_session, rule_set_id, bracket=2, category="extra_turn", allowed=True, max_count=1
    )
    await brackets.set_constraint(
        db_session,
        rule_set_id,
        bracket=2,
        category="extra_turn",
        allowed=False,
        max_count=0,
        enforcement="advisory",
    )
    await brackets.set_constraint(
        db_session, rule_set_id, bracket=5, category="game_changer", allowed=True
    )
    await brackets.set_combo_policy(
        db_session,
        rule_set_id,
        bracket=3,
        combo_card_count=2,
        combo_result_tags=["win", "infinite_mana"],
        intent_dependent=True,
        description="Late-game two-card combos.",
    )

    db_session.expire_all()
    loaded = await brackets.get_rule_set(db_session, rule_set_id)

    assert loaded is not None
    assert loaded.assumed_bracket == 3
    assert {(c.category, c.oracle_id) for c in loaded.category_cards} == listed
    assert {
        (c.bracket, c.category, c.allowed, c.max_count, c.enforcement) for c in loaded.constraints
    } == {
        (2, "extra_turn", False, 0, "advisory"),
        (5, "game_changer", True, None, "hard"),
    }
    assert len(loaded.constraints) == 2
    [policy] = loaded.combo_policies
    assert (policy.bracket, policy.combo_card_count) == (3, 2)
    assert policy.combo_result_tags == ["infinite_mana", "win"]
    assert policy.intent_dependent is True
    assert policy.description == "Late-game two-card combos."


async def test_draft_edits_work_end_to_end(db_session: AppSession) -> None:
    rule_set = await create(db_session, RuleSetFactory)
    cards = await create_batch(db_session, CardFactory, 3)
    ids = [c.oracle_id for c in cards]
    assert await brackets.add_category_cards(db_session, rule_set.id, "tutor", ids[:2]) == 2
    assert await brackets.add_category_cards(db_session, rule_set.id, "tutor", ids[1:]) == 1
    assert await brackets.remove_category_cards(db_session, rule_set.id, "tutor", ids[:1]) == 1
    first = await brackets.set_constraint(
        db_session, rule_set.id, bracket=3, category="tutor", allowed=True, max_count=3
    )
    again = await brackets.set_constraint(
        db_session,
        rule_set.id,
        bracket=3,
        category="tutor",
        allowed=True,
        max_count=None,
        enforcement="advisory",
    )
    assert again.id == first.id
    assert (again.max_count, again.enforcement) == (None, "advisory")
    await brackets.set_combo_policy(
        db_session, rule_set.id, bracket=2, combo_card_count=2, combo_result_tags=["win", "win"]
    )
    policy = await brackets.set_combo_policy(
        db_session, rule_set.id, bracket=2, combo_card_count=3, combo_result_tags=["win", "inf"]
    )
    assert (policy.combo_card_count, policy.combo_result_tags) == (3, ["inf", "win"])
    updated = await brackets.update_rule_set(db_session, rule_set.id, notes="x", assumed_bracket=3)
    assert (updated.notes, updated.assumed_bracket) == ("x", 3)
    assert await _count(db_session, BracketCategoryCard) == 2
    await brackets.delete_rule_set(db_session, rule_set.id)
    assert await _count(db_session, BracketRuleSet) == 0
    assert await _count(db_session, BracketConstraint) == 0
    assert await _count(db_session, BracketComboPolicy) == 0


async def test_every_change_to_a_published_rule_set_is_refused(db_session: AppSession) -> None:
    rule_set = await create_synthetic_rule_set(db_session, published=True, cards_per_category=1)
    card = await create(db_session, CardFactory)
    some = rule_set.category_cards[0]
    calls = {
        "update": brackets.update_rule_set(db_session, rule_set.id, notes="changed"),
        "delete": brackets.delete_rule_set(db_session, rule_set.id),
        "add": brackets.add_category_cards(db_session, rule_set.id, "tutor", [card.oracle_id]),
        "remove": brackets.remove_category_cards(
            db_session, rule_set.id, some.category, [some.oracle_id]
        ),
        "constraint": brackets.set_constraint(
            db_session, rule_set.id, bracket=1, category="tutor", allowed=False
        ),
        "combo": brackets.set_combo_policy(db_session, rule_set.id, bracket=1, combo_card_count=9),
    }
    for name, call in calls.items():
        with pytest.raises(brackets.RuleSetPublishedError) as info:
            await call
        assert info.value.code == "rule_set_published", name
        assert info.value.status_code == 409
    loaded = await brackets.get_rule_set(db_session, rule_set.id)
    assert loaded is not None
    assert loaded.notes == ""
    assert (len(loaded.category_cards), len(loaded.constraints)) == (4, 20)


async def test_a_correction_is_a_new_version(db_session: AppSession) -> None:
    published = await create(db_session, PublishedRuleSetFactory)
    corrected = await brackets.create_rule_set(
        db_session,
        version_label=published.version_label + "-fix",
        effective_date=published.effective_date,
        retrieved_on=published.retrieved_on,
        assumed_bracket=2,
    )
    assert corrected.status == "draft"
    await brackets.update_rule_set(db_session, corrected.id, notes="fixed")


async def test_an_unknown_rule_set_is_not_found_and_an_unknown_category_is_invalid(
    db_session: AppSession,
) -> None:
    with pytest.raises(brackets.RuleSetInvalidError):
        await brackets.add_category_cards(db_session, uuid4(), "nope", [])
    with pytest.raises(NotFoundError):
        await brackets.update_rule_set(db_session, uuid4(), notes="x")


async def test_invalid_values_and_duplicate_versions_are_rejected(db_session: AppSession) -> None:
    rule_set = await create(db_session, RuleSetFactory)
    with pytest.raises(brackets.RuleSetInvalidError):
        await brackets.set_constraint(
            db_session, rule_set.id, bracket=6, category="tutor", allowed=True
        )
    with pytest.raises(brackets.RuleSetInvalidError):
        await brackets.set_constraint(
            db_session, rule_set.id, bracket=1, category="tutor", allowed=True, enforcement="soft"
        )
    with pytest.raises(brackets.RuleSetInvalidError):
        await brackets.set_constraint(
            db_session, rule_set.id, bracket=1, category="tutor", allowed=True, max_count=-1
        )
    with pytest.raises(brackets.RuleSetInvalidError):
        await brackets.set_combo_policy(db_session, rule_set.id, bracket=0, combo_card_count=2)
    with pytest.raises(brackets.RuleSetVersionTakenError):
        await brackets.create_rule_set(
            db_session,
            version_label=rule_set.version_label,
            effective_date=date(2026, 1, 1),
            retrieved_on=date(2026, 1, 1),
            assumed_bracket=2,
        )


async def _insert_listing(session: AppSession, rule_set_id: UUID, oracle_id: UUID) -> None:
    """Insert one listing inside a savepoint, so a rejection leaves the session usable."""
    async with session.begin_nested():
        session.add(
            BracketCategoryCard(rule_set_id=rule_set_id, category="tutor", oracle_id=oracle_id)
        )
        await session.flush()


async def test_the_database_rejects_a_card_listed_twice_and_an_unknown_card(
    db_session: AppSession,
) -> None:
    rule_set = await create(db_session, RuleSetFactory)
    card = await create(db_session, CardFactory)
    await brackets.add_category_cards(db_session, rule_set.id, "tutor", [card.oracle_id])
    with pytest.raises(IntegrityError):
        await _insert_listing(db_session, rule_set.id, card.oracle_id)
    with pytest.raises(IntegrityError):
        await _insert_listing(db_session, rule_set.id, uuid4())
