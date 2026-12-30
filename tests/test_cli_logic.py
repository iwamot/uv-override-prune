from pathlib import Path

import pytest

from uv_override_prune.analyze_logic import Result
from uv_override_prune.audit_logic import AuditReport, AuditTargets, EntryResult
from uv_override_prune.cli_logic import (
    closing_lines,
    counted,
    entry_line,
    failure_line,
    is_missing_uv,
    missing_file_line,
    opening_notes,
    section_line,
    shown_path,
    unpruned_line,
    unreadable_line,
)

DEMO = Path("/demo")
NOTHING = AuditTargets("", DEMO, None, {}, False, (("override-dependencies", ()),))
UNLOCKED = AuditTargets(
    "", DEMO, None, {}, False, (("override-dependencies", ("foo>=1",)),)
)
LOCKED = AuditTargets(
    "", DEMO, "", {}, False, (("override-dependencies", ("foo>=1",)),)
)

PRUNE = EntryResult("override-dependencies", "foo>=1.0", Result("prune", "2.0"))
KEEP = EntryResult("override-dependencies", "foo>=1.0", Result("keep", "0.9"))
ERROR = EntryResult("override-dependencies", "a b", Result("error", "parse error"))


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        (None, "./pyproject.toml"),
        (Path("pyproject.toml"), "pyproject.toml"),
        (Path("../日本/a.toml"), "../日本/a.toml"),
        (Path("/x/y.toml"), "/x/y.toml"),
    ],
)
def test_shown_path(given: Path | None, expected: str):
    assert shown_path(given) == expected


@pytest.mark.parametrize(
    ("shown", "expected"),
    [("./pyproject.toml", "File not found: ./pyproject.toml")],
)
def test_missing_file_line(shown: str, expected: str):
    assert missing_file_line(shown) == expected


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (
            PermissionError(13, "Permission denied"),
            (
                "error: cannot read pyproject.toml or uv.lock: "
                "[Errno 13] Permission denied"
            ),
        ),
        # A ValueError too, but about the file and not about its TOML.
        (
            UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"),
            (
                "error: cannot read pyproject.toml or uv.lock: 'utf-8' codec can't "
                "decode byte 0xff in position 0: invalid start byte"
            ),
        ),
        (
            ValueError("Unexpected end of file at line 1 col 0"),
            "error: malformed pyproject.toml: Unexpected end of file at line 1 col 0",
        ),
    ],
)
def test_unreadable_line(error: Exception, expected: str):
    assert unreadable_line(error) == expected


@pytest.mark.parametrize(
    ("targets", "uv", "expected"),
    [
        (LOCKED, None, True),
        (LOCKED, "/bin/uv", False),
        (NOTHING, None, False),
        (NOTHING, "/bin/uv", False),
    ],
)
def test_is_missing_uv(targets: AuditTargets, uv: str | None, expected: bool):
    assert is_missing_uv(targets, uv) == expected


@pytest.mark.parametrize(
    ("shown", "error", "expected"),
    [
        (
            "a.toml",
            OSError(28, "No space left on device"),
            "error: cannot prune a.toml: [Errno 28] No space left on device",
        ),
        (
            "a.toml",
            ValueError("no entry foo in override-dependencies"),
            "error: cannot prune a.toml: no entry foo in override-dependencies",
        ),
    ],
)
def test_unpruned_line(shown: str, error: Exception, expected: str):
    assert unpruned_line(shown, error) == expected


@pytest.mark.parametrize(
    ("error", "expected"),
    [(BrokenPipeError(32, "Broken pipe"), "error: [Errno 32] Broken pipe")],
)
def test_failure_line(error: Exception, expected: str):
    assert failure_line(error) == expected


@pytest.mark.parametrize(
    ("targets", "expected"),
    [
        (
            UNLOCKED,
            ["note: uv.lock not found; evaluating against a fresh resolution"],
        ),
        # An empty uv.lock is one.
        (LOCKED, []),
        (NOTHING, []),
    ],
)
def test_opening_notes(targets: AuditTargets, expected: list[str]):
    assert opening_notes(targets) == expected


@pytest.mark.parametrize(
    ("entries", "expected"),
    [
        ([], "0 entries"),
        (["a"], "1 entry"),
        (["a", "a"], "2 entries"),
        (["a"] * 11, "11 entries"),
    ],
)
def test_counted(entries: list[str], expected: str):
    assert counted(entries) == expected


@pytest.mark.parametrize(
    ("items", "expected"),
    [
        (["foo", "bar"], "=== override-dependencies (2 entries) ==="),
        (["foo"], "=== override-dependencies (1 entry) ==="),
    ],
)
def test_section_line(items: list[str], expected: str):
    assert section_line("override-dependencies", items) == expected


@pytest.mark.parametrize(
    ("entry", "result", "items", "expected"),
    [
        # As in the README: the values are in one column.
        (
            "aiohttp>=3.13.5",
            Result("keep", "3.13.3"),
            ["aiohttp>=3.13.5", "httpx~=0.28"],
            "[KEEP]  aiohttp>=3.13.5  3.13.3",
        ),
        (
            "httpx~=0.28",
            Result("prune", "0.28.1"),
            ["aiohttp>=3.13.5", "httpx~=0.28"],
            "[PRUNE] httpx~=0.28      0.28.1",
        ),
        (
            "foo===1.0",
            Result("skip", "(unsupported-specifier)"),
            ["foo===1.0"],
            "[SKIP]  foo===1.0  (unsupported-specifier)",
        ),
        ("a b", Result("error", "parse error"), [], "[ERROR] a b  parse error"),
    ],
)
def test_entry_line(entry: str, result: Result, items: list[str], expected: str):
    assert entry_line(entry, result, items) == expected


@pytest.mark.parametrize(
    ("report", "fixed", "expected"),
    [
        (AuditReport(()), False, ["No prunable entries found."]),
        (AuditReport((KEEP,)), False, ["No prunable entries found."]),
        (
            AuditReport((KEEP, PRUNE)),
            False,
            ["Run with --fix to prune entries marked [PRUNE]."],
        ),
        (AuditReport((KEEP, PRUNE)), True, ["Pruned 1 entry from a.toml."]),
        (AuditReport((PRUNE, PRUNE)), True, ["Pruned 2 entries from a.toml."]),
        # What was not evaluated is told in each case.
        (
            AuditReport((ERROR,)),
            False,
            ["No prunable entries found.", "1 entry could not be evaluated."],
        ),
        (
            AuditReport((ERROR, PRUNE, ERROR)),
            False,
            [
                "Run with --fix to prune entries marked [PRUNE].",
                "2 entries could not be evaluated.",
            ],
        ),
        (
            AuditReport((PRUNE, ERROR)),
            True,
            ["Pruned 1 entry from a.toml.", "1 entry could not be evaluated."],
        ),
    ],
)
def test_closing_lines(report: AuditReport, fixed: bool, expected: list[str]):
    assert closing_lines(report, fixed=fixed, path="a.toml") == expected
