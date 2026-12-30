import pytest

from uv_override_prune.fetch_logic import is_unavailable


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        # An index without the file, or one that wants credentials, answers so
        # every time.
        (401, True),
        (403, True),
        (404, True),
        # The rest may pass, or say nothing about the file.
        (200, False),
        (400, False),
        (402, False),
        (405, False),
        (407, False),
        (408, False),
        (410, False),
        (429, False),
        (500, False),
        (503, False),
        (-1, False),
    ],
)
def test_is_unavailable(status: int, expected: bool):
    assert is_unavailable(status) == expected
