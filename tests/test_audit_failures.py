"""What each step of an audit answers when `uv lock`, a metadata download or
a file operation fails.

The subprocess and network calls are answered from fixtures, and each run
fails one of the calls, at every position and in every way its patch lists;
when that failure brings about calls the audit would not otherwise make, a
run also fails each of those. Every call but the removal of a copy bears on a
verdict, so a failed one must turn that verdict into an error, and nothing
else.
"""

import errno
import os
import shutil
import subprocess
import tempfile
from collections import Counter
from collections.abc import Iterator
from email.message import Message
from http.client import IncompleteRead
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError, URLError

import pytest
import tomlkit
from footfault import Failure, Patch, Result, check, run
from packaging.requirements import Requirement
from packaging.version import Version

from uv_override_prune import fetch_service
from uv_override_prune.analyze_logic import Result as Verdict
from uv_override_prune.audit_logic import AuditReport, AuditTargets
from uv_override_prune.audit_service import (
    _check_upper_bound,
    _judge_locked,
    _run_uv_lock,
    audit,
    evaluate_entry,
    evaluate_section,
    load_targets,
)

FIXTURES = Path(__file__).parent / "fixtures" / "requests"

# Locked with the real `uv lock`. requests 2.34.2 declares urllib3<3 and
# certifi without an upper bound, so the urllib3 and certifi entries make the
# audit download its metadata; the others are settled by the lock alone.
ENTRIES = {
    "override-dependencies": ["urllib3>=2.1,<2.999", "urllib3~=2.1", "idna>=3"],
    "constraint-dependencies": ["certifi<9999", "charset-normalizer>=3"],
}
PROJECT = {
    "project": {
        "name": "exp",
        "version": "0.1.0",
        "requires-python": ">=3.12",
        "dependencies": ["requests==2.34.2"],
    },
    "tool": {
        "uv": ENTRIES,
    },
}


PYPROJECT = tomlkit.dumps(PROJECT)
LOCKED = (FIXTURES / "uv.lock").read_text()
# What the project has locked before the audit, with a later urllib3 than it
# gets without its entries.
INSTALLED = LOCKED.replace('version = "2.8.1"', 'version = "2.9.0"')


def lock(args: list[str], **_: object) -> subprocess.CompletedProcess[str]:
    project = Path(args[args.index("--project") + 1])
    # uv keeps the versions that are locked where it can, so it needs them.
    assert (project / "uv.lock").read_text() == INSTALLED
    (project / "uv.lock").write_bytes(LOCKED.encode())
    return subprocess.CompletedProcess(args, 0, "", "")


def download(url: str, **_: object) -> BytesIO:
    return BytesIO((FIXTURES / "requests-2.34.2.metadata").read_bytes())


FIND_UV = Patch(shutil.which, failures=[Failure(None, label="uv not found")])
LOCK = Patch(
    subprocess.run,
    fake=lock,
    failures=[
        Failure(subprocess.CompletedProcess([], 1, "", "error"), label="exit 1"),
        Failure(subprocess.TimeoutExpired(["uv", "lock"], 180)),
        Failure(FileNotFoundError("uv")),
    ],
)

# The index says it does not serve the file. That is an answer, so the entry
# is skipped rather than reported as an error.
REFUSALS = [
    Failure(HTTPError("https://files.example", status, "", Message(), None))
    for status in (401, 403, 404)
]
DOWNLOAD = Patch(
    fetch_service.urlopen,
    fake=download,
    failures=[
        Failure(URLError("connection refused")),
        Failure(TimeoutError("timed out")),
        Failure(HTTPError("https://files.example", 500, "", Message(), None)),
        Failure(IncompleteRead(b"")),
        *REFUSALS,
    ],
)

NO_SPACE = Failure(OSError(errno.ENOSPC, "No space left on device"))
UNREADABLE = OSError(errno.EIO, "Input/output error")


def in_temporary_copy(path: Path, *_: object, **__: object) -> bool:
    return path.parent.parent == Path(tempfile.gettempdir())


# What the audit does to the copy of the project that it locks. The files of
# the project itself are read before any entry is evaluated.
COPY = [
    Patch(tempfile.mkdtemp, failures=[NO_SPACE]),
    Patch(Path.write_text, failures=[NO_SPACE]),
    Patch(Path.read_text, failures=[Failure(UNREADABLE, when=in_temporary_copy)]),
]
REMOVE = Patch(os.rmdir, failures=[NO_SPACE])
PATCHES = [FIND_UV, LOCK, DOWNLOAD, *COPY, REMOVE]


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The project's pyproject.toml, with the copies made elsewhere."""
    directory = tmp_path / "project"
    copies = tmp_path / "copies"
    directory.mkdir()
    copies.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(copies))
    (directory / "pyproject.toml").write_text(PYPROJECT)
    (directory / "uv.lock").write_text(INSTALLED)
    return directory / "pyproject.toml"


def refused[T](result: Result[T]) -> bool:
    return any(failure in REFUSALS for failure in result.failures())


def errors_due[T](result: Result[T]) -> Counter[str]:
    """The errors that the failed calls of a run are to be told as."""
    failed_locks = [
        *result.failed_calls(to=FIND_UV),
        *result.failed_calls(to=LOCK),
    ]
    downloads = [] if refused(result) else result.failed_calls(to=DOWNLOAD)
    unread = result.failed_calls(to=Path.read_text)
    unwritten = [
        *result.failed_calls(to=tempfile.mkdtemp),
        *result.failed_calls(to=Path.write_text),
    ]
    return +Counter(
        {
            "lock failed": len(failed_locks),
            "(metadata fetch failed: requests)": len(downloads),
            "(temporary copy failed: Input/output error)": len(unread),
            "(temporary copy failed: No space left on device)": len(unwritten),
        }
    )


def test_each_failure_of_an_audit_costs_one_verdict_and_is_told(project):
    happy, *failed = run(
        audit,
        args=[project],
        patches=PATCHES,
        reset=[fetch_service.fetch_metadata.cache_clear],
    )

    # The scenario reaches every patch and more than one verdict.
    assert {call.function for result in failed for call in result.failed_calls()} == {
        patch.function for patch in PATCHES
    }
    assert {e.status for e in happy.return_value.entries} == {"prune", "keep"}

    def every_entry_comes_out_as_its_verdict_unless_it_is_an_error_or_a_skip(
        result: Result[AuditReport],
    ):
        for entry, expected in zip(
            result.return_value.entries, happy.return_value.entries, strict=True
        ):
            assert (entry.section, entry.entry) == (expected.section, expected.entry)
            assert entry.status in ("error", "skip") or entry == expected

    def each_failed_call_costs_one_verdict_and_is_told(result: Result[AuditReport]):
        told = Counter(e.result.value for e in result.return_value.errors())
        assert told == errors_due(result)

    def entries_are_skipped_only_when_the_index_does_not_serve_the_metadata(
        result: Result[AuditReport],
    ):
        entries = result.return_value.entries
        skipped = {e.entry: e.result.value for e in entries if e.status == "skip"}
        needing_it = {"urllib3>=2.1,<2.999", "urllib3~=2.1", "certifi<9999"}
        lost = {e.entry for e in result.return_value.errors()}
        assert skipped == dict.fromkeys(
            needing_it - lost if refused(result) else (), "(no metadata: requests)"
        )

    check(
        failed,
        every_entry_comes_out_as_its_verdict_unless_it_is_an_error_or_a_skip,
        each_failed_call_costs_one_verdict_and_is_told,
        entries_are_skipped_only_when_the_index_does_not_serve_the_metadata,
    )


TARGETS = AuditTargets(
    text=PYPROJECT, base_dir=Path("/project"), lock_text=INSTALLED, sections=()
)


def test_an_entry_gets_its_verdict_or_the_reason_it_has_none(project):
    happy, *failed = run(
        evaluate_entry,
        args=[TARGETS, "override-dependencies", "urllib3~=2.1"],
        patches=PATCHES,
        reset=[fetch_service.fetch_metadata.cache_clear],
    )

    assert happy.return_value == Verdict("prune", "2.9.0 -> 2.8.1 (downgrade)")

    def the_reason_is_told_when_there_is_no_verdict(result: Result[Verdict]):
        if refused(result):
            expected = Verdict("skip", "(no metadata: requests)")
        elif due := errors_due(result):
            (reason,) = due
            expected = Verdict("error", reason)
        else:
            expected = happy.return_value
        assert result.return_value == expected

    check(failed, the_reason_is_told_when_there_is_no_verdict)

    # An entry that no lock could judge gets its verdict without one.
    unlocked = evaluate_entry(TARGETS, "override-dependencies", "idna===3")
    assert unlocked == Verdict("skip", "(unsupported-specifier)")


def test_a_copy_of_an_entry_is_prunable_whatever_fails_for_the_first(project):
    items = ["urllib3~=2.1", "idna>=3", "urllib3 ~= 2.1"]

    happy, *failed = run(
        evaluate_section,
        args=[TARGETS, "override-dependencies", items],
        patches=PATCHES,
        reset=[fetch_service.fetch_metadata.cache_clear],
    )

    assert [r.status for r in happy.return_value] == ["prune"] * 3

    def the_copy_is_prunable(result: Result[Iterator[Verdict]]):
        *_, copy = result.return_value
        assert copy == Verdict("prune", "(duplicate)")

    def the_others_are_evaluated_each_on_its_own(
        result: Result[Iterator[Verdict]],
    ):
        errors = Counter(r.value for r in result.return_value if r.status == "error")
        assert errors == errors_due(result)

    check(failed, the_copy_is_prunable, the_others_are_evaluated_each_on_its_own)


def test_a_requirement_is_judged_by_the_lock_and_what_could_be_read():
    happy, *failed = run(
        _judge_locked,
        args=[TARGETS, Requirement("urllib3~=2.1"), tomlkit.parse(LOCKED)],
        patches=[DOWNLOAD],
        reset=[fetch_service.fetch_metadata.cache_clear],
    )

    assert happy.return_value == Verdict("prune", "2.9.0 -> 2.8.1 (downgrade)")

    def it_is_not_pruned_on_metadata_that_was_not_read(result: Result[Verdict]):
        assert result.return_value == (
            Verdict("skip", "(no metadata: requests)")
            if refused(result)
            else Verdict("error", "(metadata fetch failed: requests)")
        )

    check(failed, it_is_not_pruned_on_metadata_that_was_not_read)

    # What needs no metadata.
    lock_doc = tomlkit.parse(LOCKED)
    extra = _judge_locked(TARGETS, Requirement("idna[all]>=3"), lock_doc)
    assert (extra.status, extra.value.split(" ", 1)[1]) == (
        "keep",
        "(adds the extra all)",
    )
    assert _judge_locked(TARGETS, Requirement("idna!=1"), lock_doc).status == "prune"

    # A version that either lock does not record is not known.
    unrecorded = '[[package]]\nname = "demo"\nsource = { virtual = "." }\n'
    recorded = unrecorded.replace("source", 'version = "0.0.0"\nsource')
    for before, after in [(unrecorded, unrecorded), (unrecorded, recorded)]:
        targets = AuditTargets("", Path("/project"), before, ())
        verdict = _judge_locked(targets, Requirement("demo>=0"), tomlkit.parse(after))
        assert verdict == Verdict("skip", "(dynamic-metadata)")


# Entries for packages that requests needs, each with why it is not to be
# pruned for its upper bound: requests declares urllib3<3 and any certifi.
@pytest.mark.parametrize(
    ("entry", "verdict"),
    [
        ("urllib3~=2.1", None),
        (
            "certifi<9999",
            Verdict("keep", "1.0, 2.0 (may go past the upper bound later)"),
        ),
    ],
)
def test_an_upper_bound_is_not_dropped_on_metadata_that_was_not_read(entry, verdict):
    lock_doc = tomlkit.parse(LOCKED)
    resolved = [Version("2.0"), Version("1.0"), Version("2.0")]

    happy, *failed = run(
        _check_upper_bound,
        args=[Requirement(entry), resolved, lock_doc],
        patches=[DOWNLOAD],
        reset=[fetch_service.fetch_metadata.cache_clear],
    )

    assert happy.return_value == verdict

    def the_reason_is_told(result: Result[Verdict | None]):
        assert result.return_value == (
            Verdict("skip", "(no metadata: requests)")
            if refused(result)
            else Verdict("error", "(metadata fetch failed: requests)")
        )

    check(failed, the_reason_is_told)


def test_a_lock_succeeds_only_when_uv_says_so(tmp_path):
    happy, *failed = run(
        _run_uv_lock,
        args=[tmp_path],
        patches=[FIND_UV, LOCK],
        reset=[lambda: (tmp_path / "uv.lock").write_text(INSTALLED)],
    )

    assert happy.return_value is True

    def a_failed_lock_is_told(result: Result[bool]):
        assert result.return_value is False

    check(failed, a_failed_lock_is_told)


def test_a_project_that_cannot_be_read_is_not_taken_for_one_without_a_lockfile(
    project,
):
    runs = run(
        load_targets,
        args=[project],
        patches=[Patch(Path.read_text, failures=[Failure(UNREADABLE)])],
    )

    targets = next(runs).return_value
    assert targets.text == PYPROJECT
    assert targets.base_dir == project.parent
    assert targets.lock_text == INSTALLED
    assert targets.sections == tuple(
        (section, tuple(entries)) for section, entries in ENTRIES.items()
    )

    def the_failed_read_is_raised(result: Result[AuditTargets]):
        assert result.raised is UNREADABLE

    assert check(runs, the_failed_read_is_raised) == 2
