from itertools import permutations, product
from pathlib import Path
from tempfile import TemporaryDirectory

import tomlkit
from enumeration import sequences
from packaging.version import Version

from uv_override_prune.analyze import Result
from uv_override_prune.core import (
    AuditReport,
    AuditTargets,
    EntryResult,
    apply_fix,
    audit,
    evaluate_section,
    load_targets,
)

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


SECTIONS = ["override-dependencies", "constraint-dependencies"]
# Text that TOML has to quote or escape, and text outside ASCII.
NOTES = ["", 'say "hi" \\ bye', "日本語\nnext line"]


def test_audit_report_preserves_outcomes_and_failure_priority():
    # Equal ranks across categories check that the report keeps the order the
    # entries arrived in.
    pool = list(product([0, 1], SECTIONS, ["foo>=1.0", "bar>=2.0"], ["2.0"]))
    singles = [[]] + [[row] for row in pool]
    cases = list(product(singles, repeat=4))
    for category in range(4):
        for rows in sequences(pool, 2):
            case = [[], [], [], []]
            case[category] = rows
            cases.append(tuple(case))
    cases += [
        (
            [
                (3, SECTIONS[0], "foo>=1.0", "2.0"),
                (1, SECTIONS[1], "bar>=2.0", "3.0"),
                (2, SECTIONS[0], "foo>=1.0", "(duplicate)"),
            ],
            [(0, SECTIONS[1], "foo>=1.0", "1.0")],
            [(4, SECTIONS[0], "baz>=3.0", "(has-marker)")],
            [(5, SECTIONS[1], "baz>=3.0", "lock failed")],
        ),
        ([(0, SECTIONS[0], "foo>=1.0", "2.0")], [], [], []),
    ]
    cases += [
        (
            [(0, SECTIONS[0], "foo>=1.0", note)],
            [],
            [],
            [(1, SECTIONS[1], "bar>=2.0", note)],
        )
        for note in NOTES
    ]
    for case in cases:
        check_report_outcomes_and_failure_priority(*case)


def check_report_outcomes_and_failure_priority(prunable, kept, skipped, errors):
    def ordered(status, rows):
        return sorted(
            [
                (rank, EntryResult(section, raw, Result(status=status, value=value)))
                for rank, section, raw, value in rows
            ],
            key=lambda row: row[0],
        )

    prune_rows = ordered("prune", prunable)
    error_rows = ordered("error", errors)
    entries = tuple(
        entry
        for _, entry in sorted(
            prune_rows + ordered("keep", kept) + ordered("skip", skipped) + error_rows,
            key=lambda row: row[0],
        )
    )
    expected_prunable = [entry for _, entry in prune_rows]
    expected_errors = [entry for _, entry in error_rows]
    expected_sections: dict[str, list[str]] = {}
    for entry in expected_prunable:
        expected_sections.setdefault(entry.section, []).append(entry.entry)

    report = AuditReport(entries=entries)
    assert report.prunable() == expected_prunable
    assert report.errors() == expected_errors
    assert report.by_section() == expected_sections
    assert report.exit_code(fixed=False) == (2 if errors else int(bool(prunable)))
    assert report.exit_code(fixed=True) == (2 if errors else 0)
    assert report.entries == entries


# Identities group equivalent spellings; reasons state the expected public
# outcome before any lock resolution is needed.
PREFLIGHT_CASES = [
    ("ge", "{name}>={version}.0", "(dynamic-metadata)"),
    ("ge", "{alias} >= {version}.0.0", "(dynamic-metadata)"),
    ("gt", "{name}>{version}.0", "(dynamic-metadata)"),
    ("lower-bounds", "{name}>={version}.0,>{version}.1", "(dynamic-metadata)"),
    ("extras", "{name}[feature]>={version}.0", "(dynamic-metadata)"),
    ("eq", "{name}=={version}.0", "(dynamic-metadata)"),
    ("compatible", "{name}~={version}.0", "(dynamic-metadata)"),
    ("ne", "{name}!={version}.0", "(unsupported-specifier)"),
    ("le", "{name}<={version}.0", "(dynamic-metadata)"),
    ("lt", "{name}<{version}.0", "(dynamic-metadata)"),
    ("arbitrary", "{name}==={version}.0", "(unsupported-specifier)"),
    ("exclusion", "{name}>={version}.0,!={version}.1", "(unsupported-specifier)"),
    ("range", "{name}>={version}.0,<{version}.2", "(dynamic-metadata)"),
    ("unbounded", "{name}", "(unsupported-specifier)"),
    ("url", "{name} @ https://example.com/package.whl", "(unsupported-specifier)"),
    ("marked-ge", '{name}>={version}.0; python_version >= "3.10"', "(has-marker)"),
    ("marked-eq", '{name}=={version}.0; python_version >= "3.10"', "(has-marker)"),
    (
        None,
        '{{ package = {{ name = "{name}" }}, dependencies = ["dep>={version}.0"] }}',
        "(scoped)",
    ),
    (None, "not a valid req", "parse error"),
]


def test_section_preflight_preserves_reasons_and_duplicate_order():
    every_case = PREFLIGHT_CASES + [PREFLIGHT_CASES[0], PREFLIGHT_CASES[-1]]
    metadata = [
        (section, name, version, field, list(other_fields))
        for section, name, version, field in product(
            SECTIONS,
            ["foo", "some-package", "flask-login"],
            [1, 10],
            ["dependencies", "optional-dependencies", "requires-python"],
        )
        for length in range(3)
        for other_fields in permutations(
            ["version", "classifiers", "readme", "license"], length
        )
    ]
    runs = [(*fields, every_case) for fields in metadata]
    runs += [
        ("override-dependencies", "foo", 1, "dependencies", [], cases)
        for cases in sequences(PREFLIGHT_CASES, 2)
    ]
    for run in runs:
        check_preflight_reasons_and_duplicate_order(*run)


def check_preflight_reasons_and_duplicate_order(
    section, name, version, field, other_fields, cases
):
    identities = [identity for identity, _, _ in cases]
    expected = [
        Result("prune", "(duplicate)")
        if identity is not None and identities.index(identity) != index
        else Result("error" if reason == "parse error" else "skip", reason)
        for index, (identity, _, reason) in enumerate(cases)
    ]
    items = [
        template.format(
            name=name, alias=name.upper().replace("-", "_"), version=version
        )
        for _, template, _ in cases
    ]
    original = items.copy()
    targets = AuditTargets(
        text=tomlkit.dumps(
            {
                "project": {"name": "demo", "dynamic": [field, *other_fields]},
                "tool": {"uv": {section: items}},
            }
        ),
        base_dir=Path("/"),
        lock_text=None,
        sections=((section, tuple(items)),),
    )
    assert list(evaluate_section(targets, section, items)) == expected
    assert items == original


def test_fix_removes_selected_occurrences_and_preserves_project():
    # A row is (version, copies kept, copies removed).
    row_lists = [None, *sequences(list(product([1], range(3), range(3))), 2)]
    other = [(1, 1, 2), (2, 2, 0)]
    cases = [(rows, None, "", False) for rows in row_lists]
    cases += [(other, rows, "", False) for rows in row_lists]
    cases += [
        ([(1, 1, 2), (2, 2, 0)], [(1, 0, 2)], note, locked)
        for note, locked in product(NOTES, [False, True])
    ]
    cases.append((None, [], "", False))
    for case in cases:
        check_fix_removes_selected_occurrences(*case)


def check_fix_removes_selected_occurrences(overrides, constraints, note, locked):
    metadata = {
        "project": {"name": "demo", "description": note},
        "tool": {"other": {"note": note}},
    }
    prefix = "# Project metadata\n" + tomlkit.dumps(metadata)
    lines = [prefix, "\n[tool.uv]\n"]
    before_sections: dict[str, list[str]] = {}
    remaining: dict[str, list[str]] = {}
    removals: dict[str, list[str]] = {}
    untouched = [prefix]
    for section, rows in (
        ("override-dependencies", overrides),
        ("constraint-dependencies", constraints),
    ):
        if rows is None:
            continue
        header = f"# Keep {section}\n{section} = [\n"
        lines.append(header)
        untouched.append(f"# Keep {section}\n")
        before_sections[section] = []
        remaining[section] = []
        removals[section] = []
        for index, (version, kept, removed) in enumerate(rows):
            raw = f"pkg{index}>={version}.0"
            for deleted, count in ((True, removed), (False, kept)):
                for copy in range(count):
                    label = "remove" if deleted else "keep"
                    line = f'    "{raw}",  # {section} {label} {index}-{copy}\n'
                    lines.append(line)
                    before_sections[section].append(raw)
                    if deleted:
                        removals[section].append(raw)
                    else:
                        remaining[section].append(raw)
                        untouched.append(line)
        lines.append("]\n")
    original = "".join(lines)
    expected = {
        "project": metadata["project"],
        "tool": {"other": {"note": note}, "uv": remaining},
    }
    lock_text = "version = 1\n# Keep locked versions\n"
    with TemporaryDirectory() as directory:
        root = Path(directory)
        path = root / "pyproject.toml"
        lock = root / "uv.lock"
        path.write_text(original)
        if locked:
            lock.write_text(lock_text)
        before = load_targets(path)
        assert before.text == original
        assert before.base_dir == root
        assert before.lock_text == (lock_text if locked else None)
        assert before.sections == tuple(
            (section, tuple(entries)) for section, entries in before_sections.items()
        )

        apply_fix(path, removals)
        after = load_targets(str(path))
        assert tomlkit.parse(after.text) == expected
        assert after.base_dir == before.base_dir
        assert after.lock_text == before.lock_text
        assert after.sections == tuple(
            (section, tuple(entries)) for section, entries in remaining.items()
        )
        assert all(fragment in after.text for fragment in untouched)
        assert lock.exists() == locked
        apply_fix(path, {})
        assert path.read_text() == after.text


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


def test_scoped_override_is_read_as_written_and_left_by_fix():
    scoped = '{ package = { name = "httpx" }, dependencies = ["anyio>=4.0"] }'
    original = (
        '[project]\nname = "demo"\n\n[tool.uv]\n'
        f'override-dependencies = [\n    "idna>=3.0",\n    {scoped},\n]\n'
    )
    with TemporaryDirectory() as directory:
        path = Path(directory) / "pyproject.toml"
        path.write_text(original)
        targets = load_targets(path)
        assert targets.sections == (("override-dependencies", ("idna>=3.0", scoped)),)
        results = list(
            evaluate_section(targets, "override-dependencies", [scoped, scoped])
        )
        assert results == [Result("skip", "(scoped)"), Result("skip", "(scoped)")]

        apply_fix(path, {"override-dependencies": ["idna>=3.0"]})
        assert load_targets(path).sections == (("override-dependencies", (scoped,)),)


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
