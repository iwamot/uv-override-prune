"""Download of the core metadata that indexes serve next to wheels."""

from functools import cache
from urllib.error import HTTPError
from urllib.request import urlopen

# The index does not serve the file, or not without credentials.
_UNAVAILABLE = {401, 403, 404}


@cache
def fetch_metadata(url: str) -> str | None:
    """Download a metadata file, or return None when it is not available.

    Raises OSError when the download fails for another reason.
    """
    try:
        with urlopen(f"https://{url.removeprefix('https://')}", timeout=30) as res:
            return res.read().decode()
    except HTTPError as e:
        if e.code in _UNAVAILABLE:
            return None
        raise
