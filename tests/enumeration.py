from collections.abc import Iterator, Sequence
from itertools import product
from typing import TypeVar

T = TypeVar("T")


def sequences(items: Sequence[T], max_length: int) -> Iterator[list[T]]:
    """Every sequence of items up to max_length long, empty first."""
    for length in range(max_length + 1):
        yield from (list(s) for s in product(items, repeat=length))
