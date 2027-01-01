"""The bracket rule-set migration (S-5.1.1) on a throwaway database."""

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from tests.migration_support import alembic_config, temporary_database

REVISION = "b4894c9a4cf2"
TABLES = {
    "bracket_rule_sets",
    "bracket_category_cards",
    "bracket_constraints",
    "bracket_combo_policies",
}
INSERT_SET = text(
    "INSERT INTO bracket_rule_sets (id, version_label, effective_date, retrieved_on, "
    "assumed_bracket, created_at, updated_at, status, published_at) VALUES "
    "('00000000-0000-7000-8000-000000000001', 'v1', '2026-01-01', '2026-01-02', 2, now(), now(), "
    ":status, :published_at)"
)


def _parent() -> str:
    parent = ScriptDirectory.from_config(alembic_config()).get_revision(REVISION).down_revision
    assert isinstance(parent, str)
    return parent


def test_upgrade_on_an_empty_database_downgrade_and_no_drift(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with temporary_database(monkeypatch) as url:
        command.upgrade(alembic_config(), "head")
        command.check(alembic_config())
        engine = create_engine(url)
        try:
            assert set(inspect(engine).get_table_names()) >= TABLES
            command.downgrade(alembic_config(), _parent())
            assert not TABLES & set(inspect(engine).get_table_names())
            command.upgrade(alembic_config(), "head")
            command.check(alembic_config())
        finally:
            engine.dispose()


def test_the_database_rejects_a_published_set_without_a_publish_time_and_a_bad_bracket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with temporary_database(monkeypatch) as url:
        command.upgrade(alembic_config(), "head")
        engine = create_engine(url)
        try:
            with pytest.raises(IntegrityError), engine.begin() as conn:
                conn.execute(INSERT_SET, {"status": "published", "published_at": None})
            with engine.begin() as conn:
                conn.execute(INSERT_SET, {"status": "draft", "published_at": None})
            with pytest.raises(IntegrityError), engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO bracket_constraints (id, rule_set_id, bracket, category, "
                        "allowed, enforcement) VALUES "
                        "('00000000-0000-7000-8000-000000000002', "
                        "'00000000-0000-7000-8000-000000000001', 6, 'tutor', true, 'hard')"
                    )
                )
        finally:
            engine.dispose()
