"""What the answers of an index say."""

# In seconds.
FETCH_TIMEOUT = 30

# The index does not serve the file, or not without credentials.
_UNAVAILABLE = frozenset({401, 403, 404})


def is_unavailable(status: int) -> bool:
    """Whether an HTTP status says that the index does not serve the file."""
    return status in _UNAVAILABLE
