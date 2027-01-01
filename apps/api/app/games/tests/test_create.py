"""Unit tests of the internals of game creation."""

from app.games.services.create import SHORT_CODE_ALPHABET, generate_short_code


def test_short_codes_have_six_characters_without_look_alikes() -> None:
    assert not set("0O1IL") & set(SHORT_CODE_ALPHABET)
    for _ in range(200):
        code = generate_short_code()
        assert len(code) == 6
        assert set(code) <= set(SHORT_CODE_ALPHABET)
