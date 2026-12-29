"""Whole audits of real projects on disk, with the real `uv lock`."""

from itertools import permutations
from pathlib import Path
from tempfile import TemporaryDirectory

import tomlkit
from packaging.version import Version

from uv_override_prune.analyze_logic import Result
from uv_override_prune.audit_service import EntryResult, audit

FIXTURES = Path(__file__).parent / "fixtures"

# The fixture uv.lock was produced with `httpx==0.23.0`; the range here is
# what a project looks like once its pin has been relaxed but not relocked.
LOCK_AWARE_PYPROJECT = """\
[project]
name = "exp"
version = "0.1.0"
requires-python = ">=3.12"
dependencies = ["httpx>=0.23"]

[tool.uv]
override-dependencies = ["httpcore>=1.0"]
"""


def test_audit_skips_only_projects_with_dynamic_resolution_metadata():
    critical = ["dependencies", "optional-dependencies", "requires-python"]
    others = [
        [],
        ["version"],
        ["description", "classifiers", "readme"],
        ["version", "description", "classifiers", "readme", "license", "urls"],
    ]
    cases = [("absent", [], [], 0), ("static", [], [], 0)]
    cases += [
        ("dynamic", list(critical_fields), other_fields, position)
        for length in range(3)
        for critical_fields in permutations(critical, length)
        for other_fields in others
        for position in sorted({0, len(other_fields)})
    ]
    for case in cases:
        check_skips_only_dynamic_resolution_metadata(*case)


def check_skips_only_dynamic_resolution_metadata(
    mode, critical_fields, other_fields, position
):
    # The two input groups encode whether resolution needs a build; their
    # interleaving must not change whether a dependency-free project is audited.
    fields = other_fields.copy()
    for field in critical_fields:
        fields.insert(position, field)
    blocked = mode == "dynamic" and bool(critical_fields)
    expected = (
        Result("skip", "(dynamic-metadata)") if blocked else Result("prune", "(unused)")
    )
    for section in ("override-dependencies", "constraint-dependencies"):
        raw = "unused-demo>=1.0"
        document: dict[str, object] = {"tool": {"uv": {section: [raw]}}}
        if mode != "absent":
            project: dict[str, object] = {"name": "demo"}
            if mode != "dynamic" or "version" not in fields:
                project["version"] = "1.2.3"
            if mode == "dynamic":
                project["dynamic"] = fields
            document["project"] = project
        original = tomlkit.dumps(document)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "pyproject.toml"
            path.write_text(original)
            report = audit(path)
            assert report.entries == (EntryResult(section, raw, expected),)
            assert path.read_text() == original
            assert not path.with_name("uv.lock").exists()


def test_audit_keeps_override_the_locked_versions_still_need(tmp_path):
    """Runs the real `uv lock` against PyPI.

    httpx 0.23.0 is locked and requires httpcore<0.16, so without the
    override `uv lock` downgrades httpcore. A from-scratch resolution
    would upgrade httpx instead and report the override as prunable.
    """
    (tmp_path / "pyproject.toml").write_text(LOCK_AWARE_PYPROJECT)
    lock = (FIXTURES / "lock_aware" / "uv.lock").read_text()
    (tmp_path / "uv.lock").write_text(lock)

    report = audit(tmp_path / "pyproject.toml")

    assert [e.status for e in report.entries] == ["keep"]
    assert Version(report.entries[0].result.value) < Version("1.0")
    assert (tmp_path / "uv.lock").read_text() == lock


def test_audit_locks_a_project_with_a_dynamic_version(tmp_path):
    """Runs the real `uv lock` against PyPI.

    hatch-vcs would need the sources and the git history to compute the
    version, neither of which exists in the temp dir the audit locks in.
    """
    (tmp_path / "pyproject.toml").write_text(
        """\
[project]
name = "exp"
dynamic = ["version"]
requires-python = ">=3.12"
dependencies = ["idna>=2"]

[build-system]
requires = ["hatchling", "hatch-vcs"]
build-backend = "hatchling.build"

[tool.hatch.version]
source = "vcs"

[tool.uv]
override-dependencies = ["idna>=3.0"]
"""
    )

    report = audit(tmp_path / "pyproject.toml")

    assert [e.status for e in report.entries] == ["prune"]


def test_audit_reports_a_lock_that_fails_as_an_error(tmp_path):
    """Runs the real `uv lock`, which fails before contacting an index
    because the path source does not exist.

    An entry whose lock fails was not evaluated, so it must not read as
    prunable, and the audit must not pass with or without --fix.
    """
    original = """\
[project]
name = "exp"
version = "0.1.0"
requires-python = ">=3.12"
dependencies = ["missing-local"]

[tool.uv]
override-dependencies = ["unused-demo>=1.0"]
constraint-dependencies = ["unused-demo>=1.0"]

[tool.uv.sources]
missing-local = { path = "missing-local" }
"""
    (tmp_path / "pyproject.toml").write_text(original)

    report = audit(tmp_path / "pyproject.toml")

    assert report.entries == tuple(
        EntryResult(section, "unused-demo>=1.0", Result("error", "lock failed"))
        for section in ("override-dependencies", "constraint-dependencies")
    )
    assert report.exit_code(fixed=False) == 2
    assert report.exit_code(fixed=True) == 2
    assert (tmp_path / "pyproject.toml").read_text() == original


def test_audit_prunes_upper_bounds_only_when_something_else_enforces_them(tmp_path):
    """Runs the real `uv lock` and reads metadata from PyPI.

    requests 2.32.3 declares urllib3<3 and certifi without an upper bound;
    requests 2.28.0 declares urllib3<1.27.
    """
    cases = [
        ("requests==2.32.3", "urllib3~=2.1", "prune", ""),
        ("requests==2.32.3", "urllib3>=2.1,<2.999", "keep", "upper bound later)"),
        ("requests==2.32.3", "certifi<9999", "keep", "upper bound later)"),
        ("requests==2.28.0", "urllib3>=1.26,<3", "prune", ""),
        ("urllib3<3", "urllib3<3", "prune", ""),
        ("requests==2.32.3", "urllib3!=2.0", "prune", ""),
        ("requests==2.32.3", "urllib3!=3.0", "prune", ""),
        ("requests==2.32.3", "certifi!=9999", "keep", "excluded version later)"),
        ("requests==2.32.3", "requests[socks]>=2", "keep", "the extra socks)"),
    ]
    for index, (dependency, entry, status, suffix) in enumerate(cases):
        project = tmp_path / str(index)
        project.mkdir()
        text = tomlkit.dumps(
            {
                "project": {
                    "name": "exp",
                    "version": "0.1.0",
                    "requires-python": ">=3.12",
                    "dependencies": [dependency],
                },
                "tool": {"uv": {"override-dependencies": [entry]}},
            }
        )
        (project / "pyproject.toml").write_text(text)

        (result,) = audit(project / "pyproject.toml").entries

        assert result.status == status, (dependency, entry, result)
        assert result.result.value.endswith(suffix), (dependency, entry, result)
