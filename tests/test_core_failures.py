"""What an audit reports when `uv lock` or a metadata download fails.

The audit's subprocess and network calls are answered from fixtures, and
each run fails exactly one of them, at every position and in every way its
boundary lists. Every call in the scenario bears on a verdict, so whatever
fails, the audit must not raise, no entry may come out as anything but its
verdict without failures or an error, and the exit code must say the audit
is incomplete.
"""

import subprocess
from email.message import Message
from http.client import IncompleteRead
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError, URLError

import tomlkit
from footfault import Boundary, cases, raises, returns

from uv_override_prune import fetch
from uv_override_prune.analyze import Result
from uv_override_prune.core import AuditReport, audit

FIXTURES = Path(__file__).parent / "fixtures" / "requests"

# Locked with the real `uv lock`. requests 2.34.2 declares urllib3<3 and
# certifi without an upper bound, so the urllib3 and certifi entries make the
# audit download its metadata; the others are settled by the lock alone.
PROJECT = {
    "project": {
        "name": "exp",
        "version": "0.1.0",
        "requires-python": ">=3.12",
        "dependencies": ["requests==2.34.2"],
    },
    "tool": {
        "uv": {
            "override-dependencies": [
                "urllib3>=2.1,<2.999",
                "urllib3~=2.1",
                "idna>=3",
            ],
            "constraint-dependencies": ["certifi<9999", "charset-normalizer>=3"],
        }
    },
}


def lock(args: list[str], **_: object) -> subprocess.CompletedProcess[str]:
    project = Path(args[args.index("--project") + 1])
    (project / "uv.lock").write_text((FIXTURES / "uv.lock").read_text())
    return subprocess.CompletedProcess(args, 0, "", "")


def download(url: str, **_: object) -> BytesIO:
    return BytesIO((FIXTURES / "requests-2.34.2.metadata").read_bytes())


LOCK = Boundary(
    subprocess,
    "run",
    answer=lock,
    failures=[
        returns("exit 1", lambda: subprocess.CompletedProcess([], 1, "", "error")),
        raises(lambda: subprocess.TimeoutExpired(["uv", "lock"], 180)),
        raises(lambda: FileNotFoundError("uv")),
    ],
)

# A download that the index answers with 401, 403 or 404 is not among the
# failures: that is the index saying it does not serve the file, which the
# audit reports as a skip.
DOWNLOAD = Boundary(
    fetch,
    "urlopen",
    answer=download,
    failures=[
        raises(lambda: URLError("connection refused")),
        raises(lambda: TimeoutError("timed out")),
        raises(lambda: HTTPError("https://files.example", 500, "", Message(), None)),
        raises(lambda: IncompleteRead(b"")),
    ],
)


def test_a_failed_lock_or_download_only_ever_turns_a_verdict_into_an_error(
    tmp_path,
):
    (tmp_path / "pyproject.toml").write_text(tomlkit.dumps(PROJECT))
    (tmp_path / "uv.lock").write_text((FIXTURES / "uv.lock").read_text())

    happy, *failed = cases(
        lambda: audit(tmp_path / "pyproject.toml"),
        [LOCK, DOWNLOAD],
        before=fetch.fetch_metadata.cache_clear,
    )

    assert isinstance(happy.result, AuditReport)
    # The scenario reaches both boundaries and more than one verdict.
    assert {call.boundary for call in happy.calls} == {LOCK, DOWNLOAD}
    assert {e.status for e in happy.result.entries} == {"prune", "keep"}
    for case in failed:
        report = case.result
        assert isinstance(report, AuditReport)
        for entry, expected in zip(report.entries, happy.result.entries, strict=True):
            assert entry.result in (
                expected.result,
                Result("error", entry.result.value),
            ), (str(case), entry)
        if case.failed_call is not None and case.failed_call.boundary is LOCK:
            assert [e.result for e in report.errors()] == [
                Result("error", "lock failed")
            ], (str(case), report)
        assert report.exit_code(fixed=False) == 2, str(case)
        assert report.exit_code(fixed=True) == 2, str(case)
