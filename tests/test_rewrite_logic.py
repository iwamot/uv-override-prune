import re
from collections.abc import Mapping
from itertools import permutations, product
from pathlib import Path

import tomlkit
from enumeration import sequences
from packaging.requirements import Requirement
from packaging.version import Version

from uv_override_prune.rewrite_logic import (
    _absolute,
    _get_table,
    _index_locations,
    _is_requirement,
    _is_text,
    _paths,
    _patterns,
    _texts,
    dynamic_build_fields,
    entry_text,
    get_uv_array,
    pin_dynamic_version,
    prepare_modified_text,
    remove_entries,
    rewrite_paths,
)

# Text that TOML has to quote or escape, and text outside ASCII.
DESCRIPTIONS = ["", 'say "hi" \\ bye', "日本語\nnext line"]


def test_rewriting_paths_keeps_their_targets_and_everything_else():
    # Path lists matter only where a table holds them, so the other layouts
    # take one list.
    structures = [
        (source_mode, workspace_mode, sources, sources[::-1] + [0], readme)
        for source_mode, workspace_mode in product(
            ["absent", "empty", "git", "paths", "path lists"],
            ["absent", "exclude", "members"],
        )
        for sources in (
            sequences(range(5), 2)
            if source_mode.startswith("path") or workspace_mode == "members"
            else [[]]
        )
        for readme in (len(sources), 4)
    ]
    texts = [
        (directory, name, description)
        for directory, name, description in product(
            ["demo", "X-_0"], ["local-pkg", "日本語 pkg", "a_b-C"], DESCRIPTIONS
        )
    ]
    cases = [("demo", "local-pkg", "", *structure) for structure in structures]
    cases += [(*text, "paths", "members", [0, 3], [4, 1], 2) for text in texts]
    cases.append(
        (
            "demo",
            "local-pkg",
            "",
            "paths",
            "members",
            [0, 1, 2, 3, 4],
            [4, 3, 2, 1, 0, 0],
            0,
        )
    )
    for case in cases:
        check_path_targets_and_other_metadata(*case)


def check_path_targets_and_other_metadata(
    directory, name, description, source_mode, workspace_mode, sources, members, readme
):
    base = Path("/projects") / directory / "project"
    # Any `..` stays for uv to follow.
    spellings = [
        (name, f"{base}/{name}"),
        (f"./{name}", f"{base}/{name}"),
        (f"nested/../{name}", f"{base}/nested/../{name}"),
        (f"../{name}", f"{base}/../{name}"),
        (f"/absolute/../{name}", f"/absolute/../{name}"),
    ]

    def document(
        source_paths, member_paths, excluded, readme_path, readme_form, entries
    ):
        project: dict[str, object] = {"name": "demo", "description": description}
        if readme_form != "absent":
            project["readme"] = {
                "string": readme_path,
                "file": {"file": readme_path, "content-type": "text/markdown"},
                "inline": {"text": description, "content-type": "text/markdown"},
            }[readme_form]
        uv: dict[str, object] = {"override-dependencies": entries}
        if source_mode != "absent":
            source_table: dict[str, object] = {}
            if source_mode not in ("absent", "empty"):
                source_table["remote"] = {
                    "git": "https://example.com/repo.git",
                    "branch": "main",
                }
            if source_mode == "path lists":
                source_table["local"] = [
                    {"path": path, "marker": f"python_version == '3.{i}'"}
                    for i, path in enumerate(source_paths)
                ]
            if source_mode == "paths":
                source_table.update(
                    {
                        f"pkg{i}": {"path": path, "editable": True}
                        for i, path in enumerate(source_paths)
                    }
                )
                # Not a path: uv is left to refuse it.
                source_table["number"] = {"path": 42}
            uv["sources"] = source_table
        if workspace_mode != "absent":
            workspace: dict[str, object] = {"exclude": [f"{excluded}excluded/*"]}
            if workspace_mode == "members":
                workspace["members"] = member_paths
            uv["workspace"] = workspace
        return {"project": project, "tool": {"uv": uv, "other": {"note": description}}}

    for readme_form in ("absent", "inline", "string", "file"):
        original = tomlkit.dumps(
            document(
                [spellings[i][0] for i in sources],
                [spellings[i][0] for i in members],
                "",
                spellings[readme][0],
                readme_form,
                ["foo>=1.0"],
            )
        )
        expected = document(
            [spellings[i][1] for i in sources],
            [spellings[i][1] for i in members],
            f"{base}/",
            spellings[readme][1],
            readme_form,
            ["foo>=1.0"],
        )
        result = rewrite_paths(original, base)
        assert tomlkit.parse(result) == expected
        assert rewrite_paths(result, base) == result


def test_an_index_is_anchored_at_the_directory_unless_it_is_a_url():
    stay = ["https://example.com/simple", "file:///wheels", "/wheels", "ftp://a/b"]
    move = ["wheels", "./wheels", "../wheels", "a/b:c", "日本語"]

    def document(locations: list[str]) -> dict[str, object]:
        one, *others = locations
        uv = {
            "index": [{"name": "i", "url": url, "default": True} for url in locations],
            "index-url": one,
            "extra-index-url": others,
            "find-links": locations,
        }
        return {"tool": {"uv": uv}}

    for picked in permutations([*stay, *move], 2):
        moved = [
            f"/demo/{at.removeprefix('./')}" if at in move else at for at in picked
        ]
        result = rewrite_paths(tomlkit.dumps(document([*picked])), Path("/demo"))
        assert tomlkit.parse(result) == document(moved)


# What a document can hold where a path or the location of an index is looked
# for: `path N` where there is one, and what is none elsewhere.
PATH_HOLDERS = [
    {"project": {"name": "demo", "readme": "path 1", "version": "1"}},
    {"project": {"readme": {"file": "path 2", "content-type": "text/plain"}}},
    {"project": {"readme": {"text": "none"}}},
    {"tool": {"uv": {"sources": {"a": {"path": "path 3"}, "b": {"git": "none"}}}}},
    {"tool": {"uv": {"sources": {"a": [{"path": "path 4"}, {"path": "path 5"}]}}}},
    {"tool": {"uv": {"sources": {"a": [{"index": "none"}, {"path": 1}]}}}},
    {"tool": {"uv": {"workspace": {"members": ["none"]}}}},
    {"tool": {"other": {"path": "none", "members": ["none"]}}},
]
PATTERN_HOLDERS = [
    {"tool": {"uv": {"workspace": {"members": ["path 1", "path 2"]}}}},
    {"tool": {"uv": {"workspace": {"exclude": ["path 3"], "members": []}}}},
    {"tool": {"uv": {"sources": {"a": {"path": "none"}}}}},
    {"tool": {"other": {"path": "none", "members": ["none"]}}},
]
INDEX_HOLDERS = [
    {"index": [{"url": "path 1", "name": "none"}, {"url": "path 2"}]},
    {"index": [{"name": "none"}]},
    {"index-url": "path 3", "cache-dir": "none"},
    {"extra-index-url": ["path 4", "path 5"]},
    {"find-links": ["path 6"], "index": []},
    {},
]


def test_every_path_of_a_document_is_found_and_nothing_else():
    for holder in PATH_HOLDERS:
        doc = tomlkit.parse(tomlkit.dumps(holder))
        found = [str(held[key]) for held, key in _paths(doc)]
        assert sorted(found) == sorted(set(re.findall(r"path \d", str(holder))))


def test_every_pattern_of_a_document_is_found_and_nothing_else():
    for holder in PATTERN_HOLDERS:
        doc = tomlkit.parse(tomlkit.dumps(holder))
        found = [str(held[key]) for held, key in _patterns(doc)]
        assert sorted(found) == sorted(set(re.findall(r"path \d", str(holder))))


def test_a_rewritten_pattern_names_what_it_named_in_its_directory(tmp_path):
    patterns = ["packages/*", "packages/[ab]", "./packages/a", "*", "packages/?", "no"]
    # Each has a sibling that its name would match as a pattern.
    for name in ["plain", "a[b]c", "abc", "st*r", "star", "wh?t", "what", "[!x]", "y"]:
        directory = tmp_path / name
        for package in ("a", "b", "cc"):
            (directory / "packages" / package).mkdir(parents=True)
        workspace = {"members": patterns, "exclude": patterns}
        text = tomlkit.dumps({"tool": {"uv": {"workspace": workspace}}})
        rewritten = tomlkit.parse(rewrite_paths(text, directory)).unwrap()
        for found in rewritten["tool"]["uv"]["workspace"].values():
            for pattern, absolute in zip(patterns, found, strict=True):
                named = {*Path("/").glob(absolute.removeprefix("/"))}
                assert named == {*directory.glob(pattern)}


def test_every_location_of_an_index_is_found_and_nothing_else():
    for holder in INDEX_HOLDERS:
        doc = tomlkit.parse(tomlkit.dumps({"tool": {"uv": holder}}))
        found = [str(held[key]) for held, key in _index_locations(doc)]
        assert sorted(found) == sorted(set(re.findall(r"path \d", str(holder))))


def test_text_is_found_under_its_key_alone_or_in_a_list():
    for value in ["a", "", ["a", "b"], ["a", 1, "b"], [], 1, True, {"key": "a"}]:
        held = {"key": value, "other": "a"}
        places = _texts(held, "key")
        items = [*value] if isinstance(value, list) else [value]
        assert [where[key] for where, key in places] == [
            each for each in items if isinstance(each, str)
        ]
        # Setting a place sets it in the table.
        for where, key in places:
            where[key] = "set"
        changed = ["set" if isinstance(each, str) else each for each in items]
        now = changed if isinstance(value, list) else changed[0]
        assert held == {"key": now, "other": "a"}
        assert _texts(held, "missing") == []
    for no_table in ["key", ["key"], None, 1]:
        assert _texts(no_table, "key") == []


REMOVAL_TEMPLATES = [
    (True, "{name}>={version}.0"),
    (True, "{alias} >= {version}.0.0"),
    (False, "foo>=1.0"),
    (False, "{name}>={version}.1"),
    (False, "{name}>{version}.0"),
    (False, "{name}[feature]>={version}.0"),
    (False, '{name}>={version}.0; python_version >= "3.10"'),
    (False, "not a valid req"),
]
SECTIONS = ["override-dependencies", "constraint-dependencies"]


def test_preparing_lock_input_removes_only_equivalent_requirements():
    cases = [
        (section, name, version, entries, "")
        for section, name, version in product(
            SECTIONS, ["click", "bar", "some-package"], [1, 10]
        )
        for entries in sequences(REMOVAL_TEMPLATES, 2)
    ]
    cases += [
        (SECTIONS[0], "some-package", 1, entries, "")
        for entries in sequences(REMOVAL_TEMPLATES, 3)
        if len(entries) == 3
    ]
    cases += [
        (section, "click", 8, REMOVAL_TEMPLATES[:3], description)
        for section, description in product(SECTIONS, DESCRIPTIONS)
    ]
    cases += [
        (
            SECTIONS[0],
            "click",
            8,
            [(True, "click>=8.0"), (False, "foo>=1.0"), (True, "Click >= 8.0.0")],
            "",
        ),
        (
            SECTIONS[0],
            "bar",
            2,
            [(False, "foo>=1.0"), (True, "bar>=2.0"), (False, "baz>=3.0")],
            "",
        ),
    ]
    for case in cases:
        check_removes_only_equivalent_requirements(*case)


def check_removes_only_equivalent_requirements(
    section, name, version, entries, description
):
    target = f"{name}>={version}.0"
    entries = [
        (
            removed,
            text.format(
                name=name, alias=name.upper().replace("-", "_"), version=version
            ),
        )
        for removed, text in entries
    ]
    other = (
        "constraint-dependencies"
        if section == "override-dependencies"
        else "override-dependencies"
    )
    project = {"name": "demo", "version": "1.2.3", "description": description}
    retained = {
        section: [text for removed, text in entries if not removed],
        other: [target],
    }
    expected = {"project": project, "tool": {"uv": retained}}
    before = {
        "project": project,
        "tool": {"uv": {**retained, section: [text for _, text in entries]}},
    }
    result = prepare_modified_text(tomlkit.dumps(before), section, target, Path("/"))
    assert tomlkit.parse(result) == expected
    assert prepare_modified_text(result, section, target, Path("/")) == result


def test_text_is_the_same_only_when_every_character_is():
    texts = [
        *("", " ", "\n", "anyio>=4.0", "anyio >= 4.0", "Anyio>=4.0", "anyio>=4"),
        '{ package = { name = "httpx" }, dependencies = ["anyio>=4.0"] }',
        "{ package = { name = 'httpx' }, dependencies = ['anyio>=4.0'] }",
        '{package={name="httpx"},dependencies=["anyio>=4.0"]}',
        '{ dependencies = ["anyio>=4.0"], package = { name = "httpx" } }',
        '{ package = { name = "httpx" }, dependencies = [\n"anyio>=4.0"] }',
        # One letter, and the same as a letter with a combining accent.
        *("caf\u00e9", "cafe\u0301", "日本語"),
    ]
    for (i, entry), (j, text) in product(enumerate(texts), repeat=2):
        assert _is_text(entry)(text) == (i == j), (entry, text)


# Each row is one requirement in several spellings that PEP 440 and PEP 508
# give the same meaning.
SAME_REQUIREMENTS = [
    ["foo-bar>=8.0", "Foo.Bar >= 8", "FOO__bar(>=8.0.0)", " foo-bar>=v8 "],
    ["foo-bar"],
    ["foobar>=8.0", "FooBar>=8"],
    ["foo-bar>8.0"],
    ["foo-bar>=8.0.1"],
    ["foo-bar>=1!8.0"],
    ["foo-bar<9,>=8", "foo-bar >=8.0, <9.0"],
    ["foo-bar==8.0rc1", "foo-bar==8.0.0-RC.1", "foo-bar==8c1"],
    ["foo-bar==8.0.post1", "foo-bar==8-1", "foo-bar==8.0-rev1"],
    ["foo-bar==8.0"],
    ["foo-bar==8.0+cpu.1", "foo-bar==8+CPU-1"],
    # How many parts the version has matters to these two operators.
    ["foo-bar~=8.0"],
    ["foo-bar~=8.0.0"],
    ["foo-bar==8.*"],
    ["foo-bar==8.0.*"],
    ["foo-bar!=8.*"],
    ["foo-bar[a]>=8"],
    ["foo-bar[a,z-s]>=8", "foo-bar[Z_S, a]>=8.0", "foo-bar [z.s,A,a] >=8"],
    [
        "foo-bar>=8; python_version >= '3.9'",
        'Foo_Bar>=8.0;python_version>="3.9"',
    ],
    ["foo-bar>=8; python_version >= '3.10'"],
    ["foo-bar @ https://x/a.whl", "Foo.Bar@https://x/a.whl"],
]
NO_REQUIREMENTS = ["", " ", ">=8.0", "foo-bar>=", "foo-bar (>dev)", "日本語>=8.0", "{}"]


def test_a_requirement_is_the_same_in_any_spelling_and_no_other_is():
    for asked, given in product(SAME_REQUIREMENTS, repeat=2):
        for entry, text in product(asked, given):
            same = _is_requirement(Requirement(entry))
            assert same(text) == (asked is given), (entry, text)
    for asked, text in product(SAME_REQUIREMENTS, NO_REQUIREMENTS):
        assert not _is_requirement(Requirement(asked[0]))(text), (asked, text)


DYNAMIC_FIELDS = [
    "dependencies",
    "optional-dependencies",
    "requires-python",
    "classifiers",
    "readme",
    "license",
]


def test_pinning_the_version_changes_nothing_but_a_dynamic_version():
    field_lists = [
        list(fields)
        for length in range(3)
        for fields in permutations(DYNAMIC_FIELDS, length)
    ]
    cases = [("absent", [], 0, "1.2.3")]
    cases += [("static", [], 0, v) for v in ["1.2.3", "2.0rc1", "0.1.dev1"]]
    cases += [("other_dynamic", fields, 0, "1.2.3") for fields in field_lists]
    cases += [
        ("dynamic_version", fields, position, "1.2.3")
        for fields in field_lists
        for position in range(len(fields) + 1)
    ]
    for note in DESCRIPTIONS:
        for case in cases:
            check_static_version_without_changing_other_metadata(*case, note)


def check_static_version_without_changing_other_metadata(
    mode, fields, position, static_version, note
):
    original: dict[str, object] = {
        "tool": {
            "uv": {"override-dependencies": ["foo>=1.0"]},
            "other": {"note": note},
        }
    }
    expected: dict[str, object] = {
        "tool": {
            "uv": {"override-dependencies": ["foo>=1.0"]},
            "other": {"note": note},
        }
    }
    project: dict[str, object] = {"name": "demo"}
    expected_project = project.copy()
    if mode == "static":
        project["version"] = expected_project["version"] = static_version
    elif mode == "other_dynamic":
        project["dynamic"] = expected_project["dynamic"] = fields
    elif mode == "dynamic_version":
        dynamic = fields.copy()
        dynamic.insert(position, "version")
        project["dynamic"] = dynamic
        if fields:
            expected_project["dynamic"] = fields
    if mode != "absent":
        original["project"] = project
        expected["project"] = expected_project

    result = pin_dynamic_version(tomlkit.dumps(original))
    parsed = tomlkit.parse(result)
    if mode == "dynamic_version":
        metadata = parsed.get("project")
        assert isinstance(metadata, Mapping)
        version = metadata.get("version")
        assert isinstance(version, str)
        Version(version)
        expected_project["version"] = version
    assert parsed == expected
    assert pin_dynamic_version(result) == result


def test_lock_input_can_be_locked_in_a_directory_that_holds_nothing_else():
    text = tomlkit.dumps(
        {
            "project": {"name": "demo", "dynamic": ["version"], "readme": "README.md"},
            "tool": {"uv": {"override-dependencies": ["foo>=1.0", "bar"]}},
        }
    )
    prepared = prepare_modified_text(text, SECTIONS[0], "foo>=1.0", Path("/demo"))
    document = tomlkit.parse(prepared)
    project = document["project"]
    assert isinstance(project, Mapping)
    assert "dynamic" not in project
    assert "version" in project
    assert project["readme"] == "/demo/README.md"
    assert document["tool"] == {"uv": {SECTIONS[0]: ["bar"]}}


def test_a_path_is_anchored_at_the_directory_unless_it_is_absolute():
    for steps in sequences(["a", "..", "b c", "."], 3):
        path = "/".join(steps)
        assert _absolute(f"/{path}", Path("/x/y/z")) == f"/{path}"
        # Whatever is there, a link included, is what the path led to.
        found = _absolute(path, Path("/x/y/z")).split("/")
        assert found == ["", "x", "y", "z", *(step for step in steps if step != ".")]


def test_removing_entries_leaves_the_rest_as_it_is_written():
    entries = ["foo>=1.0", "Foo >= 1.0", "bar"]

    def written(rows: list[list[str]]) -> str:
        arrays = [
            f"{section} = [\n"
            + "".join(f'    "{entry}", # kept: {entry}\n' for entry in row)
            + "]\n"
            for section, row in zip(SECTIONS, rows, strict=True)
        ]
        return "# Settings.\n[tool.uv]\n" + "".join(arrays)

    for rows in product(sequences(entries, 2), repeat=2):
        for chosen in product((False, True), repeat=2):
            removed = {
                section: row[:1]
                for section, row, taken in zip(SECTIONS, rows, chosen, strict=True)
                if taken and row
            }
            # One copy goes for each time an entry is given.
            left = [
                row[len(removed.get(section, [])) :]
                for section, row in zip(SECTIONS, rows, strict=True)
            ]
            result = remove_entries(written(list(rows)), removed)
            assert tomlkit.parse(result) == tomlkit.parse(written(left))
            assert result.startswith("# Settings.\n[tool.uv]\n")
            for entry in left[0] + left[1]:
                assert f"# kept: {entry}\n" in result


def test_removing_an_entry_leaves_the_line_endings_and_the_bom_as_they_are():
    # Each row is an entry as text and as written. TOML ends a line with LF or
    # CRLF, and lets a table or a string of three quotes span lines.
    table = '{ package = { name = "a" },\n  dependencies = ["b>=1",\n  "c"] }'
    entries = [
        ("foo>=1.0", '"foo>=1.0"'),
        ("bar>=1,\n<2", '"""bar>=1,\n<2"""'),
        (table, table),
    ]
    for rows, ending, bom in product(
        sequences(entries, 3), ("\n", "\r\n"), ("", "\ufeff")
    ):

        def written(
            rows: list[tuple[str, str]], ending: str = ending, bom: str = bom
        ) -> str:
            lines = "".join(f"  {row}, # note\n" for _, row in rows)
            text = f"# Settings.\n[tool.uv]\n{SECTIONS[0]} = [\n{lines}]\nx = 1\n"
            return bom + text.replace("\n", ending)

        # An entry is known by its text in a reading that has only LF.
        for at, (entry, _) in enumerate(rows):
            if entry in [text for text, _ in rows[:at]]:
                continue
            result = remove_entries(written(rows), {SECTIONS[0]: [entry]})
            assert result == written(rows[:at] + rows[at + 1 :])


def test_a_build_is_needed_only_for_the_dynamic_fields_that_resolution_reads():
    read = ["dependencies", "optional-dependencies", "requires-python"]
    unread = ["version", "description", "classifiers", "readme", "license", "urls"]
    for length in range(4):
        for chosen in permutations([*read, *unread], length):
            text = tomlkit.dumps({"project": {"name": "demo", "dynamic": chosen}})
            doc = tomlkit.parse(text)
            assert sorted(dynamic_build_fields(doc)) == sorted(
                field for field in chosen if field not in unread
            )
            assert tomlkit.dumps(doc) == text
    for static in ("", '[project]\nname = "demo"\ndependencies = []\n'):
        assert dynamic_build_fields(tomlkit.parse(static)) == []


def test_the_array_of_a_section_is_the_one_in_the_document():
    entries = ["foo>=1.0", "not a valid req"]
    for first, second in product(sequences(entries, 2), repeat=2):
        held = dict(zip(SECTIONS, (first, second), strict=True))
        doc = tomlkit.parse(tomlkit.dumps({"tool": {"uv": held}}))
        for section in SECTIONS:
            assert get_uv_array(doc, section) == held[section]


def test_a_table_is_found_only_where_every_step_is_a_table():
    document = {"a": {"b": {"c": 1}, "x": "text"}, "x": ["b"]}
    tables = {(): document, ("a",): document["a"], ("a", "b"): {"c": 1}}
    doc = tomlkit.parse(tomlkit.dumps(document))
    for keys in sequences(["a", "b", "c", "x"], 3):
        assert _get_table(doc, *keys) == tables.get(tuple(keys))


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
        shown = [entry_text(item) for item in doc["tool"]["uv"][section]]
        assert shown == [text for _, text in rows]


def test_a_scoped_override_is_removed_by_its_text_and_the_rest_stays():
    tables = [
        '{ package = { name = "httpx" }, dependencies = ["anyio>=4.0"] }',
        '{package={name="httpx"},dependencies=["anyio>=4.0"]}',
    ]
    entries = [*tables, '"anyio>=4.0"']
    for section, rows in product(SECTIONS, sequences(entries, 3)):

        def written(rows: list[str], section: str = section) -> str:
            lines = "".join(f"  {row}, # note\n" for row in rows)
            return f"# Settings.\n[tool.uv]\n{section} = [\n{lines}]\n"

        for table in tables:
            left = tomlkit.parse(written([row for row in rows if row != table]))
            text = prepare_modified_text(written(rows), section, table, Path("/"))
            assert tomlkit.parse(text) == left
            taken = remove_entries(
                written(rows), {section: [table] * rows.count(table)}
            )
            assert tomlkit.parse(taken) == left
            assert taken.startswith("# Settings.\n[tool.uv]\n")
