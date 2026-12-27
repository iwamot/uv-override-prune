"""What an audit reports when `uv lock`, a metadata download or a file
operation fails.

The audit's subprocess and network calls are answered from fixtures, and
each run fails one of them, at every position and in every way its patch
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

import pytest
import tomlkit
from footfault import Call, Failure, Patch, Result, check, run

from uv_override_prune import analyze, fetch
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


LOCK = Patch(
    subprocess.run,
    fake=lock,
    failures=[
        Failure(subprocess.CompletedProcess([], 1, "", "error"), label="exit 1"),
        Failure(subprocess.TimeoutExpired(["uv", "lock"], 180)),
        Failure(FileNotFoundError("uv")),
    ],
)

# A download that the index answers with 401, 403 or 404 is not among the
# failures: that is the index saying it does not serve the file, which the
# audit reports as a skip.
DOWNLOAD = Patch(
    fetch.urlopen,
    fake=download,
    failures=[
        Failure(URLError("connection refused")),
        Failure(TimeoutError("timed out")),
        Failure(HTTPError("https://files.example", 500, "", Message(), None)),
        Failure(IncompleteRead(b"")),
    ],
)


def test_a_failed_lock_or_download_only_ever_turns_a_verdict_into_an_error(
    tmp_path,
):
    (tmp_path / "pyproject.toml").write_text(tomlkit.dumps(PROJECT))
    (tmp_path / "uv.lock").write_text((FIXTURES / "uv.lock").read_text())

    happy, *failed = run(
        lambda: audit(tmp_path / "pyproject.toml"),
        [LOCK, DOWNLOAD],
        reset=[fetch.fetch_metadata.cache_clear],
    )

    # The scenario reaches both patches and more than one verdict.
    assert {call.function for call in happy.calls()} == {
        LOCK.function,
        DOWNLOAD.function,
    }
    assert {e.status for e in happy.return_value.entries} == {"prune", "keep"}

    def no_entry_comes_out_as_anything_but_its_verdict_or_an_error(
        result: Result[AuditReport],
    ):
        for entry, expected in zip(
            result.return_value.entries, happy.return_value.entries, strict=True
        ):
            assert entry.result in (
                expected.result,
                analyze.Result("error", entry.result.value),
            ), entry

    def each_failed_lock_fails_its_own_verdict_and_nothing_else(
        result: Result[AuditReport],
    ):
        report = result.return_value
        locks = result.failed_calls(to=LOCK)
        if locks:
            assert [e.result for e in report.errors()] == [
                analyze.Result("error", "lock failed")
            ] * len(locks), report

    def the_exit_code_says_the_audit_is_incomplete(result: Result[AuditReport]):
        assert result.return_value.exit_code(fixed=False) == 2
        assert result.return_value.exit_code(fixed=True) == 2

    check(
        failed,
        no_entry_comes_out_as_anything_but_its_verdict_or_an_error,
        each_failed_lock_fails_its_own_verdict_and_nothing_else,
        the_exit_code_says_the_audit_is_incomplete,
    )


@pytest.mark.parametrize("status", [401, 403, 404])
def test_metadata_the_index_does_not_serve_leaves_the_entry_skipped(
    status, tmp_path, monkeypatch
):
    def refuse(url: str, **_: object) -> BytesIO:
        raise HTTPError(url, status, "", Message(), None)

    monkeypatch.setattr(subprocess, "run", lock)
    monkeypatch.setattr(fetch, "urlopen", refuse)
    fetch.fetch_metadata.cache_clear()
    (tmp_path / "pyproject.toml").write_text(tomlkit.dumps(PROJECT))
    (tmp_path / "uv.lock").write_text((FIXTURES / "uv.lock").read_text())

    report = audit(tmp_path / "pyproject.toml")

    skipped = {e.entry: e.result.value for e in report.entries if e.status == "skip"}
    assert skipped == dict.fromkeys(
        ("urllib3>=2.1,<2.999", "urllib3~=2.1", "certifi<9999"),
        "(no metadata: requests)",
    )
    assert report.errors() == []


NO_SPACE = Failure(OSError(errno.ENOSPC, "No space left on device"))


def in_temporary_copy(path: Path, *_: object, **__: object) -> bool:
    return path.parent.parent == Path(tempfile.gettempdir())


# What the audit does to the copy of the project that it locks. The files of
# the project itself are read before any entry is evaluated.
COPY = [
    Patch(tempfile.mkdtemp, failures=[NO_SPACE]),
    Patch(Path.write_text, failures=[NO_SPACE]),
    Patch(
        Path.read_text,
        failures=[
            Failure(OSError(errno.EIO, "Input/output error"), when=in_temporary_copy)
        ],
    ),
]
REMOVE = Patch(os.rmdir, failures=[NO_SPACE])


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
        Patch(subprocess.run, fake=lock),
        Patch(fetch.urlopen, fake=download),
    ]

    happy, *failed = run(
        lambda: audit(project / "pyproject.toml"),
        [*COPY, REMOVE, *answered],
        reset=[fetch.fetch_metadata.cache_clear],
    )

    assert happy.return_value.errors() == []
    assert {call.function for result in failed for call in result.failed_calls()} == {
        patch.function for patch in (*COPY, REMOVE)
    }

    def lost(result: Result[AuditReport]) -> list[EntryResult]:
        return [
            entry
            for entry, expected in zip(
                result.return_value.entries, happy.return_value.entries, strict=True
            )
            if entry != expected
        ]

    # A copy that is left behind changes no verdict.
    def costly(result: Result[AuditReport]) -> list[Call]:
        return [
            call for call in result.failed_calls() if call.function != REMOVE.function
        ]

    def each_failed_file_operation_but_a_removal_costs_one_verdict(
        result: Result[AuditReport],
    ):
        assert len(lost(result)) == len(costly(result))

    def a_lost_verdict_is_an_error_that_tells_what_failed(result: Result[AuditReport]):
        for entry in lost(result):
            assert entry.status == "error"
            assert (
                "No space left on device" in entry.result.value
                or "Input/output error" in entry.result.value
            )

    def the_exit_code_says_the_audit_is_incomplete_only_when_a_verdict_is_lost(
        result: Result[AuditReport],
    ):
        assert (result.return_value.exit_code(fixed=False) == 2) == bool(costly(result))

    check(
        failed,
        each_failed_file_operation_but_a_removal_costs_one_verdict,
        a_lost_verdict_is_an_error_that_tells_what_failed,
        the_exit_code_says_the_audit_is_incomplete_only_when_a_verdict_is_lost,
    )
