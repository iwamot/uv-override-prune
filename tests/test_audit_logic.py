from pathlib import Path

import pytest

from uv_override_prune.analyze_logic import Result, Status
from uv_override_prune.audit_logic import (
    AuditReport,
    AuditTargets,
    EntryResult,
    find_targets,
    is_locked,
    lock_command,
    lock_environment,
    lock_path_beside,
    temporary_prefix,
)

OVERRIDES, CONSTRAINTS = "override-dependencies", "constraint-dependencies"
PRUNE = EntryResult(OVERRIDES, "foo>=1.0", Result("prune", "2.0"))
COPY = EntryResult(OVERRIDES, "foo>=1.0", Result("prune", "(duplicate)"))
CONSTRAINT = EntryResult(CONSTRAINTS, "bar>=2.0", Result("prune", "2.0"))
KEEP = EntryResult(OVERRIDES, "foo>=1.0", Result("keep", "0.9"))
SKIP = EntryResult(OVERRIDES, "foo===1.0", Result("skip", "(has-marker)"))
ERROR = EntryResult(CONSTRAINTS, "a b", Result("error", "parse error"))

DEMO = Path("/demo")


@pytest.mark.parametrize(
    ("entry", "expected"),
    [(PRUNE, "prune"), (KEEP, "keep"), (SKIP, "skip"), (ERROR, "error")],
)
def test_status(entry: EntryResult, expected: Status):
    assert entry.status == expected


@pytest.mark.parametrize(
    ("report", "expected"),
    [
        (AuditReport(()), []),
        (AuditReport((KEEP, SKIP, ERROR)), []),
        (
            AuditReport((CONSTRAINT, KEEP, PRUNE, ERROR, COPY)),
            [CONSTRAINT, PRUNE, COPY],
        ),
    ],
)
def test_prunable(report: AuditReport, expected: list[EntryResult]):
    assert report.prunable() == expected


@pytest.mark.parametrize(
    ("report", "expected"),
    [
        (AuditReport(()), []),
        (AuditReport((KEEP, SKIP, PRUNE)), []),
        (AuditReport((ERROR, KEEP, PRUNE, ERROR)), [ERROR, ERROR]),
    ],
)
def test_errors(report: AuditReport, expected: list[EntryResult]):
    assert report.errors() == expected


@pytest.mark.parametrize(
    ("report", "asked", "expected"),
    [
        (AuditReport((KEEP, PRUNE)), True, True),
        (AuditReport((ERROR, PRUNE)), True, True),
        (AuditReport((KEEP, PRUNE)), False, False),
        (AuditReport((KEEP, SKIP, ERROR)), True, False),
        (AuditReport(()), True, False),
    ],
)
def test_is_to_fix(report: AuditReport, asked: bool, expected: bool):
    assert report.is_to_fix(asked=asked) is expected


@pytest.mark.parametrize(
    ("report", "fixed", "expected"),
    [
        # The exit codes that the README promises.
        (AuditReport(()), False, 0),
        (AuditReport((KEEP, SKIP)), False, 0),
        (AuditReport((KEEP, PRUNE)), False, 1),
        (AuditReport((KEEP, PRUNE)), True, 0),
        # An incomplete audit outranks what was or can be pruned.
        (AuditReport((ERROR, KEEP)), False, 2),
        (AuditReport((PRUNE, ERROR)), False, 2),
        (AuditReport((PRUNE, ERROR)), True, 2),
    ],
)
def test_exit_code(report: AuditReport, fixed: bool, expected: int):
    assert report.exit_code(fixed=fixed) == expected


@pytest.mark.parametrize(
    ("report", "expected"),
    [
        (AuditReport((KEEP, SKIP, ERROR)), {}),
        (
            AuditReport((PRUNE, KEEP, COPY, CONSTRAINT, ERROR)),
            {OVERRIDES: ["foo>=1.0", "foo>=1.0"], CONSTRAINTS: ["bar>=2.0"]},
        ),
        (AuditReport((KEEP, CONSTRAINT)), {CONSTRAINTS: ["bar>=2.0"]}),
    ],
)
def test_by_section(report: AuditReport, expected: dict[str, list[str]]):
    assert report.by_section() == expected


@pytest.mark.parametrize(
    ("targets", "expected"),
    [
        (AuditTargets("", DEMO, None, {}, False, ()), False),
        (AuditTargets("", DEMO, None, {}, False, ((OVERRIDES, ()),)), False),
        (
            AuditTargets(
                "", DEMO, None, {}, False, ((OVERRIDES, ()), (CONSTRAINTS, ("a",)))
            ),
            True,
        ),
    ],
)
def test_has_entries(targets: AuditTargets, expected: bool):
    assert targets.has_entries == expected


@pytest.mark.parametrize(
    ("environment", "expected"),
    [
        (
            {"PATH": "/bin", "UV_FROZEN": "1", "UV_OFFLINE": "1", "UV_LOCKED": "1"},
            {"PATH": "/bin", "UV_OFFLINE": "1"},
        ),
        ({"UV_FROZEN": "", "X": ""}, {"X": ""}),
        ({"UV_LOCKED": "false"}, {}),
        ({"UV_FROZEN_X": "1"}, {"UV_FROZEN_X": "1"}),
        ({}, {}),
    ],
)
def test_lock_environment(environment: dict[str, str], expected: dict[str, str]):
    assert lock_environment(environment) == expected


@pytest.mark.parametrize(
    ("uv", "project_dir", "expected"),
    [
        (
            "/bin/uv",
            Path("/demo/a b"),
            ["/bin/uv", "lock", "--project", "/demo/a b", "--no-progress"],
        ),
    ],
)
def test_lock_command(uv: str, project_dir: Path, expected: list[str]):
    assert lock_command(uv, project_dir) == expected


@pytest.mark.parametrize(
    ("status", "expected"),
    [(0, True), (1, False), (2, False), (-9, False), (None, False)],
)
def test_is_locked(status: int | None, expected: bool):
    assert is_locked(status) == expected


@pytest.mark.parametrize(
    ("pyproject", "expected"),
    [
        (Path("/demo/pyproject.toml"), Path("/demo/uv.lock")),
        (Path("pyproject.toml"), Path("uv.lock")),
        (Path("/demo/other.toml"), Path("/demo/uv.lock")),
        (Path(), Path("uv.lock")),
    ],
)
def test_lock_path_beside(pyproject: Path, expected: Path):
    assert lock_path_beside(pyproject) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [("pyproject.toml", ".pyproject.toml."), ("", "..")],
)
def test_temporary_prefix(name: str, expected: str):
    assert temporary_prefix(name) == expected


@pytest.mark.parametrize(
    ("text", "lock_text", "expected"),
    [
        ("", None, AuditTargets("", DEMO, None, {}, False, ())),
        (
            "[project]\nname = 'demo'\n[tool.other]\nx = 1\n",
            "version = 1\n",
            AuditTargets(
                "[project]\nname = 'demo'\n[tool.other]\nx = 1\n",
                DEMO,
                "version = 1\n",
                {"version": 1},
                False,
                (),
            ),
        ),
        # The sections come in one order, the entries in theirs.
        (
            (
                "[tool.uv]\nconstraint-dependencies = ['b', 'a b']\n"
                "override-dependencies = ['idna>=3']\n"
            ),
            None,
            AuditTargets(
                "[tool.uv]\nconstraint-dependencies = ['b', 'a b']\n"
                "override-dependencies = ['idna>=3']\n",
                DEMO,
                None,
                {},
                False,
                ((OVERRIDES, ("idna>=3",)), (CONSTRAINTS, ("b", "a b"))),
            ),
        ),
        (
            "[tool.uv]\noverride-dependencies = [{ x = 1 }, 3]\n",
            None,
            AuditTargets(
                "[tool.uv]\noverride-dependencies = [{ x = 1 }, 3]\n",
                DEMO,
                None,
                {},
                False,
                ((OVERRIDES, ("{ x = 1 }", "3")),),
            ),
        ),
        (
            "[tool.uv]\nconstraint-dependencies = []\n",
            None,
            AuditTargets(
                "[tool.uv]\nconstraint-dependencies = []\n",
                DEMO,
                None,
                {},
                False,
                ((CONSTRAINTS, ()),),
            ),
        ),
        # uv can lock the first of these only by building it.
        (
            "[project]\ndynamic = ['dependencies']\n",
            None,
            AuditTargets(
                "[project]\ndynamic = ['dependencies']\n", DEMO, None, {}, True, ()
            ),
        ),
        (
            "[project]\ndynamic = ['version']\n",
            None,
            AuditTargets(
                "[project]\ndynamic = ['version']\n", DEMO, None, {}, False, ()
            ),
        ),
        # `uv lock` is left to refuse a uv.lock that is no TOML.
        ("", "[[", AuditTargets("", DEMO, "[[", {}, False, ())),
    ],
)
def test_find_targets(text: str, lock_text: str | None, expected: AuditTargets):
    assert find_targets(text, DEMO, lock_text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("a = { b = 1, b = 2 }\n", ValueError('Key "b" already exists.')),
        (
            "[tool.uv]\noverride-dependencies = 'idna>=3'\n",
            ValueError("[tool.uv] override-dependencies is not a list"),
        ),
        (
            "[tool.uv]\nconstraint-dependencies = { a = 1 }\n",
            ValueError("[tool.uv] constraint-dependencies is not a list"),
        ),
    ],
)
def test_find_targets_refuses(text: str, expected: ValueError):
    assert repr(find_targets(text, DEMO, None)) == repr(expected)
