"""What a metadata download answers when the request or the reading fails."""

from email.message import Message
from http.client import HTTPException, IncompleteRead
from io import BytesIO
from urllib.error import HTTPError, URLError

from footfault import Failure, Patch, Result, check, run

from uv_override_prune import fetch_service

URL = "https://files.example/demo.whl.metadata"
# Text in no one encoding, as old metadata may have.
METADATA = "Name: demo\nAuthor: 日本語".encode() + b" \xe9\n"


class CutShort(BytesIO):
    """A response whose connection is lost while it is read."""

    def read(self, *_: object) -> bytes:
        raise IncompleteRead(b"Metadata")


def refusal(status: int) -> Failure:
    return Failure(HTTPError(URL, status, "", Message(), None))


NOT_SERVED = [refusal(status) for status in (401, 403, 404)]
DOWNLOAD = Patch(
    fetch_service.urlopen,
    fake=lambda url, **_: BytesIO(METADATA),
    failures=[
        *NOT_SERVED,
        *(refusal(status) for status in (400, 410, 429, 500, 503)),
        Failure(URLError("connection refused")),
        Failure(TimeoutError("timed out")),
        Failure(CutShort(), label="cut short"),
    ],
)


def test_only_metadata_the_index_does_not_serve_is_taken_for_unavailable():
    runs = run(
        fetch_service.fetch_metadata,
        args=[URL],
        patches=[DOWNLOAD],
        reset=[fetch_service.fetch_metadata.cache_clear],
    )

    assert next(runs).return_value == METADATA

    def metadata_not_served_is_unavailable(result: Result[bytes | None]):
        if result.failures()[0] in NOT_SERVED:
            assert result.raised is None
            assert result.return_value is None

    def any_other_failure_is_raised(result: Result[bytes | None]):
        if result.failures()[0] not in NOT_SERVED:
            assert isinstance(result.raised, (OSError, HTTPException))

    check(runs, metadata_not_served_is_unavailable, any_other_failure_is_raised)
