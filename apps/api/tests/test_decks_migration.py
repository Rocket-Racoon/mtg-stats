"""The decks migration (S-4.4.1) on a throwaway database."""

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect

from tests.migration_support import alembic_config, temporary_database

REVISION = "52073ac56674"
TABLES = {"decks", "deck_versions", "deck_cards"}


def _parent() -> str:
    parent = ScriptDirectory.from_config(alembic_config()).get_revision(REVISION).down_revision
    assert isinstance(parent, str)
    return parent


def test_decks_migration_upgrades_downgrades_and_leaves_no_drift(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with temporary_database(monkeypatch) as url:
        config = alembic_config()
        command.upgrade(config, _parent())
        engine = create_engine(url)
        try:
            assert not TABLES & set(inspect(engine).get_table_names())
            command.upgrade(config, REVISION)
            assert set(inspect(engine).get_table_names()) >= TABLES
            decks = inspect(engine).get_foreign_keys("decks")
            assert {fk["referred_table"] for fk in decks} == {"users", "deck_versions"}
            command.check(config)
            command.downgrade(config, _parent())
            assert not TABLES & set(inspect(engine).get_table_names())
            command.upgrade(config, "head")
            command.check(config)
        finally:
            engine.dispose()
