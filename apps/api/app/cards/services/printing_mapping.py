"""Map a Scryfall card object of ``default_cards`` to a ``printings`` row (S-3.1.6)."""

from datetime import date
from typing import Any
from uuid import UUID

from app.cards.services.bulk_load import Row
from app.cards.services.card_mapping import oracle_id_of

PRINTING_COLUMNS = (
    "id",
    "oracle_id",
    "set_code",
    "set_name",
    "collector_number",
    "rarity",
    "lang",
    "released_at",
    "finishes",
    "image_uris",
    "digital",
    "oversized",
)


def _image_uris(source: dict[str, Any]) -> dict[str, Any]:
    """The object's one set of URIs, else one set per face (see ``Printing.image_uris``)."""
    if source.get("image_uris"):
        return dict(source["image_uris"])
    faces = [face.get("image_uris") or {} for face in source.get("card_faces") or []]
    return {"faces": faces} if any(faces) else {}


def printing_row(source: dict[str, Any]) -> Row | None:
    """The ``printings`` row of one object; None when it has no oracle id at all."""
    oracle_id = oracle_id_of(source)
    if oracle_id is None:
        return None
    released = source.get("released_at")
    return {
        "id": UUID(source["id"]),
        "oracle_id": oracle_id,
        "set_code": source.get("set", ""),
        "set_name": source.get("set_name", ""),
        "collector_number": source.get("collector_number", ""),
        "rarity": source.get("rarity", ""),
        "lang": source.get("lang", "en"),
        "released_at": date.fromisoformat(released) if released else None,
        "finishes": list(source.get("finishes", ())),
        "image_uris": _image_uris(source),
        "digital": bool(source.get("digital", False)),
        "oversized": bool(source.get("oversized", False)),
    }
