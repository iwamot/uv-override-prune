"""Download of the core metadata that indexes serve next to wheels."""

from functools import cache
from urllib.error import HTTPError
from urllib.request import urlopen

from .fetch_logic import FETCH_TIMEOUT, is_unavailable


@cache
def fetch_metadata(url: str) -> bytes | None:
    """Download a metadata file, or return None when it is not available.

    Raises OSError when the download fails for another reason.
    """
    try:
        # With the scheme written here, no file and no other scheme is opened.
        with urlopen(
            f"https://{url.removeprefix('https://')}", timeout=FETCH_TIMEOUT
        ) as res:
            return res.read()
    except HTTPError as e:
        if is_unavailable(e.code):
            return None
        raise
