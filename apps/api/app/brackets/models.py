"""ORM models of the ``brackets`` domain: versioned bracket rule sets (S-5.1.1).

A ``BracketRuleSet`` is one version of the bracket rules, held as data so the engine never needs a
code change when WotC updates them. It has three kinds of child rows:

- ``BracketCategoryCard``: the card list of a category (``game_changer`` and so on), keyed by
  ``oracle_id``;
- ``BracketConstraint``: for one bracket (1-5) and one category, whether the category is allowed,
  the most cards allowed and whether the limit is hard or advisory;
- ``BracketComboPolicy``: for one bracket, which combos count, whether the bracket depends on the
  deck's declared intent, and its description.

A published rule set is immutable. The guard is in ``services.rule_sets`` (not the database): a
correction is a new version.
"""

from datetime import date, datetime
from enum import StrEnum
from uuid import UUID

from sqlalchemy import (
    ARRAY,
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, IdMixin, TimestampMixin, UtcDateTime


class RuleSetStatus(StrEnum):
    """Lifecycle of a rule set: a draft can change, a published one never does."""

    DRAFT = "draft"
    PUBLISHED = "published"


class RuleCategory(StrEnum):
    """The card categories a bracket can limit."""

    GAME_CHANGER = "game_changer"
    MASS_LAND_DENIAL = "mass_land_denial"
    EXTRA_TURN = "extra_turn"
    TUTOR = "tutor"


class Enforcement(StrEnum):
    """How strictly a constraint applies: ``hard`` caps the bracket, ``advisory`` only warns."""

    HARD = "hard"
    ADVISORY = "advisory"


BRACKETS = (1, 2, 3, 4, 5)
"""The bracket numbers a rule set describes."""


def _in_list(column: str, values: list[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class BracketRuleSet(IdMixin, TimestampMixin, Base):
    """One version of the bracket rules, with its source and lifecycle."""

    __tablename__ = "bracket_rule_sets"
    __table_args__ = (
        UniqueConstraint("version_label"),
        CheckConstraint("version_label <> ''", name="version_label_not_empty"),
        CheckConstraint(_in_list("status", [s.value for s in RuleSetStatus]), name="status_valid"),
        CheckConstraint("assumed_bracket BETWEEN 1 AND 5", name="assumed_bracket_range"),
        CheckConstraint(
            "(status = 'published') = (published_at IS NOT NULL)",
            name="published_at_matches_status",
        ),
        # The engine picks the active version by effective date (S-5.1.4).
        Index("ix_bracket_rule_sets_status_effective_date", "status", "effective_date"),
    )

    version_label: Mapped[str] = mapped_column(String(64))
    effective_date: Mapped[date] = mapped_column(Date)
    source_url: Mapped[str] = mapped_column(String(2048), default="", server_default="")
    retrieved_on: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(
        String(16), default=RuleSetStatus.DRAFT.value, server_default=RuleSetStatus.DRAFT.value
    )
    notes: Mapped[str] = mapped_column(Text, default="", server_default="")
    assumed_bracket: Mapped[int] = mapped_column(SmallInteger)
    """The bracket to assume for a deck in the intent-dependent range that declares no intent."""
    published_at: Mapped[datetime | None] = mapped_column(UtcDateTime, default=None)

    category_cards: Mapped[list["BracketCategoryCard"]] = relationship(
        back_populates="rule_set", cascade="all, delete-orphan", passive_deletes=True
    )
    constraints: Mapped[list["BracketConstraint"]] = relationship(
        back_populates="rule_set", cascade="all, delete-orphan", passive_deletes=True
    )
    combo_policies: Mapped[list["BracketComboPolicy"]] = relationship(
        back_populates="rule_set", cascade="all, delete-orphan", passive_deletes=True
    )


class BracketCategoryCard(IdMixin, Base):
    """A card in a category list of a rule set, by Scryfall ``oracle_id``.

    The reference to ``cards.oracle_id`` is downward (brackets may use cards, architecture 4.2).
    """

    __tablename__ = "bracket_category_cards"
    __table_args__ = (
        UniqueConstraint("rule_set_id", "category", "oracle_id"),
        CheckConstraint(
            _in_list("category", [c.value for c in RuleCategory]), name="category_valid"
        ),
        # Reverse lookup: which rule sets list this card.
        Index("ix_bracket_category_cards_oracle_id", "oracle_id"),
    )

    rule_set_id: Mapped[UUID] = mapped_column(
        ForeignKey("bracket_rule_sets.id", ondelete="CASCADE")
    )
    category: Mapped[str] = mapped_column(String(32))
    oracle_id: Mapped[UUID] = mapped_column(ForeignKey("cards.oracle_id"))

    rule_set: Mapped[BracketRuleSet] = relationship(back_populates="category_cards")


class BracketConstraint(IdMixin, Base):
    """What one bracket allows of one category. ``max_count`` null means no limit."""

    __tablename__ = "bracket_constraints"
    __table_args__ = (
        UniqueConstraint("rule_set_id", "bracket", "category"),
        CheckConstraint("bracket BETWEEN 1 AND 5", name="bracket_range"),
        CheckConstraint(
            _in_list("category", [c.value for c in RuleCategory]), name="category_valid"
        ),
        CheckConstraint(
            _in_list("enforcement", [e.value for e in Enforcement]), name="enforcement_valid"
        ),
        CheckConstraint("max_count IS NULL OR max_count >= 0", name="max_count_nonnegative"),
    )

    rule_set_id: Mapped[UUID] = mapped_column(
        ForeignKey("bracket_rule_sets.id", ondelete="CASCADE")
    )
    bracket: Mapped[int] = mapped_column(SmallInteger)
    category: Mapped[str] = mapped_column(String(32))
    allowed: Mapped[bool] = mapped_column(Boolean)
    max_count: Mapped[int | None] = mapped_column(SmallInteger, default=None)
    enforcement: Mapped[str] = mapped_column(
        String(16), default=Enforcement.HARD.value, server_default=Enforcement.HARD.value
    )

    rule_set: Mapped[BracketRuleSet] = relationship(back_populates="constraints")


class BracketComboPolicy(IdMixin, Base):
    """The per-bracket policy: which combos count, and whether intent decides the bracket.

    Only combos with the policy's number of cards (``combo_card_count``; a commander counts as a
    card) count, and at least one of their results must be in ``combo_result_tags``. An empty tag
    list means no combo counts. ``intent_dependent`` marks a bracket whose range needs the deck's
    declared intent; ``description`` is the bracket's text for people.
    """

    __tablename__ = "bracket_combo_policies"
    __table_args__ = (
        UniqueConstraint("rule_set_id", "bracket"),
        CheckConstraint("bracket BETWEEN 1 AND 5", name="bracket_range"),
        CheckConstraint("combo_card_count >= 1", name="combo_card_count_positive"),
    )

    rule_set_id: Mapped[UUID] = mapped_column(
        ForeignKey("bracket_rule_sets.id", ondelete="CASCADE")
    )
    bracket: Mapped[int] = mapped_column(SmallInteger)
    combo_card_count: Mapped[int] = mapped_column(SmallInteger)
    combo_result_tags: Mapped[list[str]] = mapped_column(
        ARRAY(String(64)), default=list, server_default="{}"
    )
    intent_dependent: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    description: Mapped[str] = mapped_column(Text, default="", server_default="")

    rule_set: Mapped[BracketRuleSet] = relationship(back_populates="combo_policies")


__all__ = [
    "BRACKETS",
    "BracketCategoryCard",
    "BracketComboPolicy",
    "BracketConstraint",
    "BracketRuleSet",
    "Enforcement",
    "RuleCategory",
    "RuleSetStatus",
]
