"""Read a Scryfall bulk file one object at a time (S-3.1.4, decision R24).

Two shapes are accepted, told apart by their first bytes and never by the file name:

- JSON Lines, one object per line (what Scryfall serves today), read with the standard library;
- one JSON array, read with ``ijson.items(file, "item")`` (the C backend when available).

Either may be gzipped (checked by the gzip magic bytes, because a body served with
``Content-Encoding`` is already decoded on disk). Non-integer numbers arrive as ``Decimal``.
"""

import gzip
import json
import zlib
from collections.abc import Generator, Iterator
from decimal import Decimal
from pathlib import Path
from typing import IO, Any, NoReturn, cast

import ijson

GZIP_MAGIC = b"\x1f\x8b"
_BOM = b"\xef\xbb\xbf"


class BulkReadError(RuntimeError):
    """A bulk file could not be read or loaded; ``index`` is the 0-based failing object."""

    def __init__(self, index: int, message: str) -> None:
        super().__init__(f"object at index {index}: {message}")
        self.index = index


def _reject_constant(value: str) -> NoReturn:
    raise ValueError(f"{value} is not valid JSON")


def _open(path: Path) -> IO[bytes]:
    with path.open("rb") as probe:
        magic = probe.read(len(GZIP_MAGIC))
    if magic == GZIP_MAGIC:
        return cast(IO[bytes], gzip.open(path, "rb"))
    return path.open("rb")


def _is_array(stream: IO[bytes]) -> bool:
    """True when the first significant byte is ``[``; leaves the stream at the start."""
    head = stream.read(1024).removeprefix(_BOM).lstrip()
    while not head and (more := stream.read(1024)):
        head = more.lstrip()
    stream.seek(0)
    if stream.read(len(_BOM)) != _BOM:
        stream.seek(0)
    return head.startswith(b"[")


def _objects(stream: IO[bytes]) -> Iterator[Any]:
    if _is_array(stream):
        yield from ijson.items(stream, "item")
        return
    for line in stream:
        if line.strip():
            yield json.loads(line, parse_float=Decimal, parse_constant=_reject_constant)


def iter_bulk_objects(path: Path) -> Generator[dict[str, Any]]:
    """Yield the objects of a bulk file one at a time, in file order.

    Raises:
        BulkReadError: on malformed or truncated content, or an item that is not an object;
            ``index`` is the position of the object that could not be read.
    """
    index = 0
    try:
        with _open(path) as stream:
            for value in _objects(stream):
                if not isinstance(value, dict):
                    raise BulkReadError(index, "not a JSON object")
                yield value
                index += 1
    except (ValueError, ijson.JSONError, EOFError, zlib.error, gzip.BadGzipFile) as exc:
        raise BulkReadError(index, f"{type(exc).__name__}: {str(exc)[:200]}") from exc
