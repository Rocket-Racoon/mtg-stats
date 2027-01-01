"""Unit tests for the deck models, repository and version service (S-4.4.1)."""

from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.db import AppSession
from app.core.errors import NotFoundError
from app.decks import repository, services
from app.decks.models import DeckBoard, DeckCard, DeckSource
from tests.factories import (
    CardFactory,
    DeckCardFactory,
    DeckFactory,
    DeckVersionFactory,
    PrintingFactory,
    UserFactory,
    create,
)
from tests.statement_counter import StatementCounter

pytestmark = pytest.mark.usefixtures("app_schema")


async def _owner_and_card(session: AppSession) -> tuple[UUID, UUID]:
    user = await create(session, UserFactory)
    card = await create(session, CardFactory)
    return user.id, card.oracle_id


async def test_new_deck_has_no_current_version_and_is_not_archived(app_schema: AppSession) -> None:
    owner, _ = await _owner_and_card(app_schema)
    deck = await services.create_deck(app_schema, owner_id=owner, name="Elves")
    assert (deck.source, deck.source_url, deck.current_version_id, deck.archived_at) == (
        "text",
        "",
        None,
        None,
    )


async def test_unknown_source_is_rejected_by_the_database(app_schema: AppSession) -> None:
    owner, _ = await _owner_and_card(app_schema)
    with pytest.raises(IntegrityError):
        async with app_schema.begin_nested():
            await create(app_schema, DeckFactory, owner_id=owner, source="mtgo")


async def test_deck_card_rejects_zero_quantity_and_unknown_board(app_schema: AppSession) -> None:
    owner, oracle_id = await _owner_and_card(app_schema)
    deck = await create(app_schema, DeckFactory, owner_id=owner)
    version = await create(app_schema, DeckVersionFactory, deck_id=deck.id, number=1)
    for bad in ({"quantity": 0}, {"board": "sideboard"}):
        with pytest.raises(IntegrityError):
            async with app_schema.begin_nested():
                await create(
                    app_schema, DeckCardFactory, version_id=version.id, oracle_id=oracle_id, **bad
                )


async def test_version_numbers_are_unique_per_deck(app_schema: AppSession) -> None:
    owner, _ = await _owner_and_card(app_schema)
    deck = await create(app_schema, DeckFactory, owner_id=owner)
    await create(app_schema, DeckVersionFactory, deck_id=deck.id, number=1)
    with pytest.raises(IntegrityError):
        async with app_schema.begin_nested():
            await create(app_schema, DeckVersionFactory, deck_id=deck.id, number=1)


async def test_save_version_numbers_up_and_moves_the_current_pointer(
    app_schema: AppSession,
) -> None:
    owner, oracle_id = await _owner_and_card(app_schema)
    printing = await create(app_schema, PrintingFactory, oracle_id=oracle_id)
    deck = await services.create_deck(
        app_schema, owner_id=owner, name="Elves", source=DeckSource.MOXFIELD
    )
    v1 = await services.save_version(
        app_schema,
        deck_id=deck.id,
        cards=[
            services.CardInput(oracle_id, 1, DeckBoard.COMMANDER),
            services.CardInput(oracle_id, 3, printing_id=printing.id, category="Ramp"),
        ],
    )
    v2 = await services.save_version(app_schema, deck_id=deck.id, cards=[])
    assert (v1.number, v2.number, deck.current_version_id) == (1, 2, v2.id)
    loaded = (
        await app_schema.execute(
            repository.version_with_cards(deck.id, 1).execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert sorted((c.board, c.quantity, c.category) for c in loaded.cards) == [
        ("commander", 1, ""),
        ("main", 3, "Ramp"),
    ]
    assert {c.printing_id for c in loaded.cards} == {None, printing.id}


async def test_save_version_refuses_unknown_deck_and_bad_quantity(app_schema: AppSession) -> None:
    with pytest.raises(NotFoundError):
        await services.save_version(app_schema, deck_id=uuid4(), cards=[])
    owner, oracle_id = await _owner_and_card(app_schema)
    deck = await services.create_deck(app_schema, owner_id=owner, name="X")
    with pytest.raises(ValueError, match="quantity"):
        await services.save_version(
            app_schema, deck_id=deck.id, cards=[services.CardInput(oracle_id, 0)]
        )


async def test_changing_a_saved_versions_cards_is_refused(app_schema: AppSession) -> None:
    owner, oracle_id = await _owner_and_card(app_schema)
    deck = await services.create_deck(app_schema, owner_id=owner, name="X")
    v1 = await services.save_version(
        app_schema, deck_id=deck.id, cards=[services.CardInput(oracle_id)]
    )
    with pytest.raises(services.VersionImmutableError) as info:
        await services.replace_version_cards(app_schema, version_id=v1.id, cards=[])
    assert (info.value.code, info.value.status_code) == ("deck_version_immutable", 409)
    with pytest.raises(NotFoundError):
        await services.replace_version_cards(app_schema, version_id=uuid4(), cards=[])
    assert len((await app_schema.scalars(select(DeckCard))).all()) == 1


async def test_decks_for_owner_hides_archived_and_other_owners(app_schema: AppSession) -> None:
    owner, _ = await _owner_and_card(app_schema)
    other = await create(app_schema, UserFactory)
    mine = await create(app_schema, DeckFactory, owner_id=owner)
    archived = await create(app_schema, DeckFactory, owner_id=owner, archived_at=datetime.now(UTC))
    await create(app_schema, DeckFactory, owner_id=other.id)
    visible = (await app_schema.scalars(repository.decks_for_owner(owner))).all()
    everything = (
        await app_schema.scalars(repository.decks_for_owner(owner, include_archived=True))
    ).all()
    assert [d.id for d in visible] == [mine.id]
    assert {d.id for d in everything} == {mine.id, archived.id}


async def test_version_with_cards_loads_cards_in_a_constant_number_of_queries(
    app_schema: AppSession,
    count_statements: Callable[[], AbstractContextManager[StatementCounter]],
) -> None:
    owner, oracle_id = await _owner_and_card(app_schema)
    deck = await services.create_deck(app_schema, owner_id=owner, name="X")
    version = await services.save_version(
        app_schema,
        deck_id=deck.id,
        cards=[services.CardInput(oracle_id, 1 + i % 3) for i in range(30)],
    )
    version_id = version.id
    app_schema.expunge_all()
    with count_statements() as counter:
        query = repository.version_by_id_with_cards(version_id)
        loaded = (await app_schema.execute(query)).scalar_one()
        assert len(loaded.cards) == 30  # a lazy load would raise in async
    assert counter.count <= 2
