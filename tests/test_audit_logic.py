from itertools import product
from pathlib import Path

import tomlkit
from enumeration import sequences
from packaging.specifiers import SpecifierSet
from packaging.version import Version

from uv_override_prune.analyze_logic import Result
from uv_override_prune.audit_logic import (
    AuditReport,
    AuditTargets,
    EntryResult,
    _entry_text,
    find_targets,
    judge_upper_bound,
)

SECTIONS = ["override-dependencies", "constraint-dependencies"]
# Text that TOML has to quote or escape, and text outside ASCII.
NOTES = ["", 'say "hi" \\ bye', "日本語\nnext line"]


# Reports of up to three entries, over every status, with equal entries among
# them and values of any text.
ENTRIES = [
    EntryResult(section, entry, Result(status, value))
    for status, (section, entry, value) in product(
        ("prune", "keep", "skip", "error"),
        [
            (SECTIONS[0], "foo>=1.0", "2.0"),
            (SECTIONS[1], "foo>=1.0", "(duplicate)"),
            (SECTIONS[0], "bar>=2.0", NOTES[1]),
        ],
    )
]


def test_an_entry_has_the_status_of_its_result():
    for status, section, note in product(("prune", "keep", "x"), SECTIONS, NOTES):
        assert EntryResult(section, "foo>=1.0", Result(status, note)).status == status


def test_prunable_entries_are_those_to_prune_in_their_order():
    for entries in sequences(ENTRIES, 3):
        prunable = [entry for entry in entries if entry in ENTRIES[:3]]
        assert AuditReport(tuple(entries)).prunable() == prunable


def test_errors_are_the_entries_that_could_not_be_evaluated_in_their_order():
    for entries in sequences(ENTRIES, 3):
        errors = [entry for entry in entries if entry in ENTRIES[-3:]]
        assert AuditReport(tuple(entries)).errors() == errors


def test_an_error_outranks_what_can_be_pruned_in_the_exit_code():
    for entries, fixed in product(sequences(ENTRIES, 3), (False, True)):
        expected = 0
        if any(entry in ENTRIES[:3] for entry in entries) and not fixed:
            expected = 1
        if any(entry in ENTRIES[-3:] for entry in entries):
            expected = 2
        assert AuditReport(tuple(entries)).exit_code(fixed=fixed) == expected


def test_prunable_entries_are_grouped_under_their_section():
    for entries in sequences(ENTRIES, 3):
        grouped = AuditReport(tuple(entries)).by_section()
        assert all(grouped.values())
        for section in SECTIONS:
            assert grouped.get(section, []) == [
                entry.entry
                for entry in entries
                if entry in ENTRIES[:3] and entry.section == section
            ]


def targets(text: str = "", lock_text: str | None = None) -> AuditTargets:
    return AuditTargets(text=text, base_dir=Path("/"), lock_text=lock_text, sections=())


def test_a_project_has_entries_when_one_of_its_sections_does():
    for held in sequences([(), ("foo>=1.0",), ("foo>=1.0", "bar")], 2):
        sections = tuple(zip(SECTIONS, held, strict=False))
        project = AuditTargets("", Path("/"), None, sections)
        assert project.has_entries == (held not in ([], [()], [(), ()]))


def test_a_project_needs_a_build_when_resolution_reads_a_dynamic_field():
    read = ["dependencies", "optional-dependencies", "requires-python"]
    for chosen in sequences([*read, "version", "readme"], 2):
        text = tomlkit.dumps({"project": {"name": "demo", "dynamic": chosen}})
        assert targets(text).needs_build == any(field in read for field in chosen)
    assert not targets().needs_build


def test_a_project_without_a_lockfile_has_an_empty_lock():
    assert targets(lock_text=None).lock_doc == {}
    for version, names in product((1, 2), sequences(["foo", "bar"], 2)):
        lock = {"version": version, "package": [{"name": name} for name in names]}
        assert targets(lock_text=tomlkit.dumps(lock)).lock_doc == lock


# Each row is what pyproject.toml holds, and the text it is shown by.
WRITTEN_ENTRIES = [
    ('"idna>=3.0"', "idna>=3.0"),
    ("'idna>=3.0'", "idna>=3.0"),
    (
        "'click>=8.0; python_version >= \"3.10\"'",
        'click>=8.0; python_version >= "3.10"',
    ),
    ('"not a valid req"', "not a valid req"),
    *(
        (table, table)
        for table in (
            '{ package = { name = "httpx" }, dependencies = ["anyio>=4.0"] }',
            '{package={name="httpx"},dependencies=[]}',
        )
    ),
]


def test_entries_are_shown_as_their_requirement_or_as_the_table_is_written():
    for section, rows in product(SECTIONS, sequences(WRITTEN_ENTRIES, 2)):
        listed = ", ".join(written for written, _ in rows)
        doc = tomlkit.parse(f"[tool.uv]\n{section} = [{listed}]\n")
        shown = [_entry_text(item) for item in doc["tool"]["uv"][section]]
        assert shown == [text for _, text in rows]


def test_the_sections_a_project_has_are_found_with_their_entries_in_order():
    rows = [["idna>=3", "not a valid req"], ["idna>=3"], []]
    # None is a section the project does not have.
    for overrides, constraints in product([None, *rows], repeat=2):
        held = dict(zip(SECTIONS, (overrides, constraints), strict=True))
        uv = {section: value for section, value in held.items() if value is not None}
        text = tomlkit.dumps({"tool": {"uv": {"package": True, **uv}}})
        for lock_text in (None, "version = 1"):
            assert find_targets(text, Path("/demo"), lock_text) == AuditTargets(
                text=text,
                base_dir=Path("/demo"),
                lock_text=lock_text,
                sections=tuple(
                    (section, tuple(value)) for section, value in uv.items()
                ),
            )
    for text in ("", "[project]\nname = 'demo'\n", "[tool.other]\nx = 1\n"):
        assert find_targets(text, Path("/demo"), None).sections == ()


def test_an_upper_bound_holds_an_entry_unless_nothing_past_it_is_reachable():
    beyond = [SpecifierSet(">=3")]
    names = [[], ["requests"], ["requests", "botocore"]]
    for resolved, failed, unavailable in product(
        sequences([Version("2.0"), Version("1.10"), Version("1.9")], 3), names, names
    ):
        assert judge_upper_bound(resolved, [], failed, unavailable) is None
        verdict = judge_upper_bound(resolved, beyond, failed, unavailable)
        assert verdict is not None
        # What could not be read is an error, whatever else is not known.
        unknown = failed or unavailable
        assert verdict.status == (
            "error" if failed else "skip" if unavailable else "keep"
        )
        told = verdict.value.split(" (may")[0] if not unknown else verdict.value
        if unknown:
            assert told.endswith(f": {', '.join(unknown)})")
        else:
            ordered = [v for v in ("1.9", "1.10", "2.0") if Version(v) in resolved]
            assert told == ", ".join(ordered)
