"""What an audit reports when `uv lock`, a metadata download or a file
operation fails.

The audit's subprocess and network calls are answered from fixtures, and
each run fails one of them, at every position and in every way its boundary
lists; when that failure brings about calls the audit would not otherwise
make, a run also fails each of those. Every call in the scenario bears on a
verdict, so whatever fails, the audit must not raise, no entry may come out
as anything but its verdict without failures or an error, each failed lock
fails one verdict, and the exit code must say the audit is incomplete.
"""

import errno
import os
import shutil
import subprocess
import tempfile
from email.message import Message
from http.client import IncompleteRead
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError, URLError

import tomlkit
from footfault import Boundary, Call, Case, cases, check, only_when, raises, returns

from uv_override_prune import fetch
from uv_override_prune.analyze import Result
from uv_override_prune.core import AuditReport, EntryResult, audit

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
    shutil.copyfile(FIXTURES / "uv.lock", project / "uv.lock")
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
        second_failures=True,
    )

    # The scenario reaches both boundaries and more than one verdict.
    assert {call.boundary for call in happy.calls} == {LOCK, DOWNLOAD}
    assert {e.status for e in happy.result.entries} == {"prune", "keep"}

    def no_entry_comes_out_as_anything_but_its_verdict_or_an_error(
        case: Case[AuditReport],
    ):
        for entry, expected in zip(
            case.result.entries, happy.result.entries, strict=True
        ):
            assert entry.result in (
                expected.result,
                Result("error", entry.result.value),
            ), entry

    def each_failed_lock_fails_its_own_verdict_and_nothing_else(
        case: Case[AuditReport],
    ):
        report = case.result
        locks = case.failed(LOCK)
        only_when(bool(locks))
        assert [e.result for e in report.errors()] == [
            Result("error", "lock failed")
        ] * len(locks), report

    def the_exit_code_says_the_audit_is_incomplete(case: Case[AuditReport]):
        assert case.result.exit_code(fixed=False) == 2
        assert case.result.exit_code(fixed=True) == 2

    check(
        failed,
        no_entry_comes_out_as_anything_but_its_verdict_or_an_error,
        each_failed_lock_fails_its_own_verdict_and_nothing_else,
        the_exit_code_says_the_audit_is_incomplete,
    )


def no_space() -> OSError:
    return OSError(errno.ENOSPC, "No space left on device")


def in_temporary_copy(path: Path, *_: object, **__: object) -> bool:
    return path.parent.parent == Path(tempfile.gettempdir())


# What the audit does to the copy of the project that it locks. The files of
# the project itself are read before any entry is evaluated.
COPY = [
    Boundary(tempfile, "mkdtemp", failures=[raises(no_space)]),
    Boundary(Path, "write_text", failures=[raises(no_space)]),
    Boundary(Path, "read_text", failures=[raises(no_space, when=in_temporary_copy)]),
]
REMOVE = Boundary(os, "rmdir", failures=[raises(no_space)])


def test_a_failed_file_operation_costs_at_most_the_verdict_of_its_entry(
    tmp_path, monkeypatch
):
    project = tmp_path / "project"
    copies = tmp_path / "copies"
    project.mkdir()
    copies.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(copies))
    (project / "pyproject.toml").write_text(tomlkit.dumps(PROJECT))
    (project / "uv.lock").write_text((FIXTURES / "uv.lock").read_text())
    answered = [
        Boundary(subprocess, "run", answer=lock),
        Boundary(fetch, "urlopen", answer=download),
    ]

    happy, *failed = cases(
        lambda: audit(project / "pyproject.toml"),
        [*COPY, REMOVE, *answered],
        before=fetch.fetch_metadata.cache_clear,
        second_failures=True,
    )

    assert happy.result.errors() == []
    assert {call.boundary for case in failed for call in case.failed_calls} == {
        *COPY,
        REMOVE,
    }

    def lost(case: Case[AuditReport]) -> list[EntryResult]:
        return [
            entry
            for entry, expected in zip(
                case.result.entries, happy.result.entries, strict=True
            )
            if entry != expected
        ]

    # A copy that is left behind changes no verdict.
    def costly(case: Case[AuditReport]) -> list[Call]:
        return [call for call in case.failed_calls if call.boundary is not REMOVE]

    def each_failed_file_operation_but_a_removal_costs_one_verdict(
        case: Case[AuditReport],
    ):
        assert len(lost(case)) == len(costly(case))

    def a_lost_verdict_is_an_error_that_tells_what_failed(case: Case[AuditReport]):
        for entry in lost(case):
            assert entry.status == "error"
            assert "No space left on device" in entry.result.value

    def the_exit_code_says_the_audit_is_incomplete_only_when_a_verdict_is_lost(
        case: Case[AuditReport],
    ):
        assert (case.result.exit_code(fixed=False) == 2) == bool(costly(case))

    check(
        failed,
        each_failed_file_operation_but_a_removal_costs_one_verdict,
        a_lost_verdict_is_an_error_that_tells_what_failed,
        the_exit_code_says_the_audit_is_incomplete_only_when_a_verdict_is_lost,
    )
