"""The tables of a parsed uv.lock, which leaves out those that are empty."""

from collections.abc import Mapping, Sequence
from typing import cast

Table = Mapping[str, object]


def table(parent: Table, key: str) -> Table:
    """The table under `key`, empty when there is none."""
    return cast(Table, parent.get(key, {}))


def tables(parent: Table, key: str) -> list[Table]:
    """The tables listed under `key`, in a list that is the caller's own."""
    return list(cast(Sequence[Table], parent.get(key, [])))
