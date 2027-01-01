"""Public interface of the ``brackets`` domain; other code imports only from here."""

from app.brackets.services.rule_sets import (
    RuleSetInvalidError,
    RuleSetPublishedError,
    RuleSetVersionTakenError,
    add_category_cards,
    create_rule_set,
    delete_rule_set,
    get_rule_set,
    remove_category_cards,
    set_combo_policy,
    set_constraint,
    update_rule_set,
)
from app.brackets.services.spellbook import cached_deck_combos, find_deck_combos
from app.brackets.spellbook_schema import (
    ComboCard,
    ComboResult,
    CombosFound,
    ComboTemplate,
    DeckCard,
    SpellbookCombo,
    SpellbookResult,
    Unavailable,
    UnavailableReason,
)

__all__ = [
    "ComboCard",
    "ComboResult",
    "ComboTemplate",
    "CombosFound",
    "DeckCard",
    "RuleSetInvalidError",
    "RuleSetPublishedError",
    "RuleSetVersionTakenError",
    "SpellbookCombo",
    "SpellbookResult",
    "Unavailable",
    "UnavailableReason",
    "add_category_cards",
    "cached_deck_combos",
    "create_rule_set",
    "delete_rule_set",
    "find_deck_combos",
    "get_rule_set",
    "remove_category_cards",
    "set_combo_policy",
    "set_constraint",
    "update_rule_set",
]
