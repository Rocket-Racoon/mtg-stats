"""Map a Scryfall card object of ``oracle_cards`` to a ``cards`` row (S-3.1.5).

Only oracle-level values are kept: printing-specific ones (images, artist) belong to printings.
"""

from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any
from uuid import UUID

from app.cards import staging
from app.cards.services.bulk_load import Row

CARD_COLUMNS = (
    "oracle_id",
    "name",
    "mana_cost",
    "cmc",
    "type_line",
    "oracle_text",
    "colors",
    "color_identity",
    "keywords",
    "layout",
    "card_faces",
    "legalities",
    "game_changer",
    "oversized",
    "reserved",
    "missing_since",
    "default_printing_id",
)
FACE_KEYS = (
    "name",
    "mana_cost",
    "type_line",
    "oracle_text",
    "colors",
    "color_indicator",
    "power",
    "toughness",
    "loyalty",
    "defense",
)
COLOR_ORDER = "WUBRG"
REVERSIBLE = "reversible_card"


def oracle_id_of(source: Mapping[str, Any]) -> UUID | None:
    """The object's ``oracle_id``, else its first face's (``reversible_card``), else None."""
    faces = source.get("card_faces") or [{}]
    value = source.get("oracle_id") or faces[0].get("oracle_id")
    return UUID(value) if value else None


def _joined(faces: Sequence[Mapping[str, Any]], key: str, separator: str) -> str:
    return separator.join(str(face[key]) for face in faces if face.get(key))


def _colors(source: Mapping[str, Any], faces: Sequence[Mapping[str, Any]]) -> list[str]:
    if "colors" in source:
        return list(source["colors"])
    found = {color for face in faces for color in face.get("colors", ())}
    return sorted(found, key=COLOR_ORDER.index)


def card_row(source: dict[str, Any]) -> Row | None:
    """The ``cards`` row of one object; None when it has no oracle id at all.

    A ``reversible_card`` takes its face data from ``card_faces[0]`` and ranks behind any other
    entry of the same oracle id.
    """
    oracle_id = oracle_id_of(source)
    if oracle_id is None:
        return None
    layout = source.get("layout") or "normal"
    faces: list[dict[str, Any]] = source.get("card_faces") or []
    reversible = layout == REVERSIBLE and bool(faces)
    face_data = faces[0] if reversible else source
    other_faces = [] if reversible else faces
    front = other_faces[0] if other_faces else {}
    return {
        staging.RANK: int(reversible),
        "oracle_id": oracle_id,
        "name": face_data.get("name", ""),
        "mana_cost": face_data.get("mana_cost", front.get("mana_cost", "")),
        "cmc": Decimal(face_data.get("cmc", source.get("cmc", 0))),
        "type_line": face_data.get("type_line") or _joined(other_faces, "type_line", " // "),
        "oracle_text": face_data.get("oracle_text", _joined(other_faces, "oracle_text", "\n//\n")),
        "colors": _colors(face_data, other_faces),
        "color_identity": list(source.get("color_identity", ())),
        "keywords": list(source.get("keywords", ())),
        "layout": layout,
        "card_faces": [{k: face[k] for k in FACE_KEYS if k in face} for face in other_faces],
        "legalities": dict(source.get("legalities") or {}),
        "game_changer": bool(source.get("game_changer", False)),
        "oversized": bool(source.get("oversized", False)),
        "reserved": bool(source.get("reserved", False)),
        "missing_since": None,
        # Scryfall's default printing: the one its ``oracle_cards`` entry describes. It is merged
        # with the card, in the same transaction as the printing itself.
        "default_printing_id": UUID(source["id"]) if source.get("id") else None,
    }
