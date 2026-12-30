"""The tables of a parsed uv.lock, which leaves out those that are empty.

What is not of the kind that is asked for reads as if it were not there: uv
itself refuses such a file.
"""

from collections.abc import Mapping, Sequence
from typing import cast

from .parse_logic import read_toml

Table = Mapping[str, object]


def table(parent: Table, key: str) -> Table:
    """The table under `key`, empty when there is none."""
    value = parent.get(key)
    return cast(Table, value) if isinstance(value, Mapping) else {}


def tables(parent: Table, key: str) -> list[Table]:
    """The tables listed under `key`, in a list that is the caller's own."""
    return [cast(Table, each) for each in _listed(parent, key, Mapping)]


def text(parent: Table, key: str) -> str:
    """The text under `key`, empty when there is none."""
    value = parent.get(key)
    return str(value) if isinstance(value, str) else ""


def texts(parent: Table, key: str) -> list[str]:
    """The texts listed under `key`, in a list that is the caller's own."""
    return [str(each) for each in _listed(parent, key, str)]


def _listed(parent: Table, key: str, kind: type) -> list[object]:
    value = parent.get(key)
    if isinstance(value, str) or not isinstance(value, Sequence):
        return []
    return [each for each in value if isinstance(each, kind)]


def read_lock(lock_text: str | None) -> Table:
    """What a project has locked: nothing without a uv.lock.

    Nothing either when it is no TOML. `uv lock` fails on such a file, so no
    entry is judged by it.
    """
    doc = read_toml(lock_text or "")
    return {} if isinstance(doc, ValueError) else doc
