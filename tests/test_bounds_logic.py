import pytest
from packaging.specifiers import Specifier, SpecifierSet
from packaging.version import Version

from uv_override_prune.bounds_logic import (
    Consumer,
    _beyond,
    _consumer,
    _excluded_above,
    _from_next,
    _given_metadata,
    _in_groups,
    _is_of_version,
    _is_project,
    _limit_of,
    _mentions,
    _metadata_url,
    _name,
    _plain_edges,
    _project_groups,
    _ranges_in_force,
    _ranges_in_requirements,
    _reached,
    _recorded_ranges,
    find_consumers,
    ranges_beyond,
    ranges_in_metadata,
    settle_locally,
    still_reachable,
)
from uv_override_prune.lock_logic import Table

# Python turns 4300 digits into a number, but not the number after that one
# back into text.
LONG = "9" * 4300

BELOW_3, FROM_2 = SpecifierSet("<3"), SpecifierSet(">=2")
PAST_3, PAST_4 = SpecifierSet(">=3.dev0"), SpecifierSet(">=4.dev0")

WIN = "sys_platform == 'win32'"
FOO = {"name": "foo"}
A, B = {"name": "a"}, {"name": "b"}
WHEEL = {"url": "https://x/a-1.0.whl"}

# A project that depends on a, which depends on foo.
DEMO = {"name": "demo", "source": {"virtual": "."}, "dependencies": [A]}
A_NEEDS_FOO = {
    "name": "a",
    "version": "1.0",
    "dependencies": [FOO],
    "wheels": [WHEEL],
}
LOCKED_FOO = {"name": "foo", "version": "2.0"}
SERVED_A = Consumer("a", None, "https://x/a-1.0.whl.metadata")


@pytest.mark.parametrize(
    ("specifiers", "resolved", "expected"),
    [
        # What the README's examples rule out.
        (SpecifierSet("~=2.1"), [Version("2.5.0")], [PAST_3]),
        (SpecifierSet(">=2.1"), [Version("2.5.0")], []),
        (SpecifierSet("==2.5.0"), [Version("2.5.0")], [SpecifierSet(">2.5.0")]),
        (SpecifierSet(">=2,<3"), [Version("2.5")], [PAST_3]),
        (SpecifierSet("!=2.6"), [Version("2.5")], [SpecifierSet("==2.6")]),
        (SpecifierSet("!=2.6"), [Version("2.7")], []),
        (SpecifierSet("!=2.6,<3"), [Version("2.5")], [PAST_3, SpecifierSet("==2.6")]),
        (SpecifierSet("===2.5"), [Version("2.5")], []),
        (SpecifierSet(), [Version("2.5")], []),
    ],
)
def test_ranges_beyond(
    specifiers: SpecifierSet, resolved: list[Version], expected: list[SpecifierSet]
):
    assert ranges_beyond(specifiers, resolved) == expected


@pytest.mark.parametrize(
    ("spec", "resolved", "expected"),
    [
        (Specifier("!=2.5"), [Version("2.4")], "==2.5"),
        (Specifier("!=2.5"), [Version("2.5rc1")], "==2.5"),
        (Specifier("!=2.5"), [Version("2.5.post1")], None),
        (Specifier("!=2.5"), [Version("2.6")], None),
        (Specifier("!=2.5"), [], None),
        # One fork that may still move up to it is enough.
        (Specifier("!=2.5"), [Version("2.6"), Version("2.4")], "==2.5"),
        (Specifier("!=2.6rc1"), [Version("2.6.dev0")], "==2.6rc1"),
        (Specifier("!=2.6rc1"), [Version("2.6")], None),
        # Without a label, every local version is excluded; with one, that one.
        (Specifier("!=2.5+cpu"), [Version("2.5")], "==2.5+cpu"),
        (Specifier("!=2.5+cpu"), [Version("2.5+gpu")], None),
        # More of a series is above each version of it.
        (Specifier("!=2.5.*"), [Version("2.4")], "==2.5.*"),
        (Specifier("!=2.5.*"), [Version("2.5.999")], "==2.5.*"),
        (Specifier("!=2.5.*"), [Version("2.6.dev0")], None),
        (Specifier("!=1!3.*"), [Version("9.0")], "==1!3.*"),
        (Specifier("!=1!3.*"), [Version("1!4.0")], None),
        # The rest exclude nothing between what they allow.
        (Specifier("<3"), [Version("2.0")], None),
        (Specifier("==2.5"), [Version("2.0")], None),
        (Specifier("===2.5"), [Version("2.0")], None),
        (Specifier(f"!={LONG}"), [Version("2.0")], None),
        (Specifier(f"!={LONG}.*"), [Version("2.0")], None),
    ],
)
def test_excluded_above(spec: Specifier, resolved: list[Version], expected: str | None):
    assert _excluded_above(spec, resolved) == expected


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        # PEP 440: `<3` allows no pre-release of 3, unless it names one.
        (Specifier("<3"), ">=3.dev0"),
        (Specifier("<3.0rc1"), ">=3.0rc1"),
        (Specifier("<3.0.dev1"), ">=3.0.dev1"),
        (Specifier("<1!3"), ">=1!3.dev0"),
        (Specifier("<3.0.post1"), ">=3.0.post1.dev0"),
        (Specifier("<=2.5"), ">2.5"),
        (Specifier("==2.5.0"), ">2.5.0"),
        (Specifier("==2.5.0+cpu"), ">2.5.0"),
        (Specifier("==2.5.*"), ">=0!2.6.dev0"),
        (Specifier("==2.*"), ">=0!3.dev0"),
        # `~=2.1` is `>=2.1,==2.*`.
        (Specifier("~=2.1"), ">=0!3.dev0"),
        (Specifier("~=2.1.3"), ">=0!2.2.dev0"),
        (Specifier("~=2.1.3rc1"), ">=0!2.2.dev0"),
        (Specifier("~=1!2.1"), ">=1!3.dev0"),
        (Specifier(">=2.1"), None),
        (Specifier(">2.1"), None),
        (Specifier("!=2.5"), None),
        (Specifier("!=2.*"), None),
        (Specifier("===2.5"), None),
        (Specifier("===any-text"), None),
        (Specifier(f"<{LONG}"), None),
        (Specifier(f"=={LONG}.*"), None),
    ],
)
def test_beyond(spec: Specifier, expected: str | None):
    assert _beyond(spec) == expected


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        (Specifier("<3.0rc1"), Version("3.0rc1")),
        (Specifier("==2.5.*"), Version("2.5")),
        (Specifier("===any-text"), None),
        (Specifier(f"<{LONG}"), None),
    ],
)
def test_limit_of(spec: Specifier, expected: Version | None):
    assert _limit_of(spec) == expected


@pytest.mark.parametrize(
    ("epoch", "release", "expected"),
    [
        (0, (2,), ">=0!3.dev0"),
        (0, (2, 9), ">=0!2.10.dev0"),
        (1, (2, 5, 0), ">=1!2.5.1.dev0"),
        (0, (), ">=1!0.dev0"),
        (1, (), ">=2!0.dev0"),
    ],
)
def test_from_next(epoch: int, release: tuple[int, ...], expected: str):
    assert _from_next(epoch, release) == expected


@pytest.mark.parametrize(
    ("ranges", "beyond", "expected"),
    [
        ([BELOW_3], [PAST_3, PAST_4], []),
        ([SpecifierSet("<4")], [PAST_3, PAST_4], [PAST_3]),
        ([SpecifierSet("==2.*")], [PAST_3], []),
        ([SpecifierSet("<=3")], [PAST_3], [PAST_3]),
        # Only pre-releases of 3 are between the two.
        ([SpecifierSet("<3.0rc1")], [PAST_3], [PAST_3]),
        ([SpecifierSet("<=2.5")], [SpecifierSet(">2.5.0")], []),
        ([SpecifierSet("<2.6")], [SpecifierSet(">2.5.0")], [SpecifierSet(">2.5.0")]),
        ([SpecifierSet("<1!3")], [PAST_3], [PAST_3]),
        ([SpecifierSet("<2.6")], [SpecifierSet("==2.6")], []),
        ([SpecifierSet(">=2.6")], [SpecifierSet("==2.6")], [SpecifierSet("==2.6")]),
        # One of the ranges is in force, and it is not known which.
        ([BELOW_3, SpecifierSet("<4")], [PAST_3, PAST_4], [PAST_3]),
        ([BELOW_3, FROM_2], [PAST_3], [PAST_3]),
        ([BELOW_3, SpecifierSet("<2")], [PAST_3], []),
        ([SpecifierSet()], [PAST_3], [PAST_3]),
        ([], [PAST_3], [PAST_3]),
        ([BELOW_3], [], []),
    ],
)
def test_still_reachable(
    ranges: list[SpecifierSet],
    beyond: list[SpecifierSet],
    expected: list[SpecifierSet],
):
    assert still_reachable(ranges, beyond) == expected


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (
            (
                b"Metadata-Version: 2.1\nName: parent\nVersion: 1.0\n"
                b"Requires-Dist: other<1\nRequires-Dist: Foo_Bar <3,>=2\n"
            ),
            (SpecifierSet(">=2,<3"),),
        ),
        (b"Name: parent\n", ()),
        (b"Name: parent\nRequires-Dist: other\n", ()),
        (b"Name: parent\r\nRequires-Dist: foo-bar<3\r\n\r\nText.\r\n", (BELOW_3,)),
        (b"Name: parent\nRequires-Dist: foo-bar (>dev)\n", None),
        # Text that is not UTF-8, first beside the requirements, then in one.
        (
            b"Name: parent\nAuthor: \xe9\nRequires-Dist: foo-bar<3\n\n\xe9\n",
            (BELOW_3,),
        ),
        (
            (
                b"Name: parent\nRequires-Dist: foo-bar<3\n"
                b"Requires-Dist: other; extra == '\xe9'\n"
            ),
            None,
        ),
        (
            "Name: parent\nRequires-Dist: foo-bar<3\n"
            "Requires-Dist: other; extra == 'é'\n".encode(),
            (BELOW_3,),
        ),
        # What an index, or a proxy before it, may answer with in its place.
        (b"", None),
        (b"\n", None),
        (b"<!DOCTYPE html>\n<html><title>Sign in</title></html>\n", None),
        (b"Sign in: https://login.example\n", None),
        (b'{"error": "sign in"}', None),
        (b"Requires-Dist: foo-bar<3\n", None),
    ],
)
def test_ranges_in_metadata(data: bytes, expected: tuple[SpecifierSet, ...] | None):
    assert ranges_in_metadata(data, "foo-bar") == expected


@pytest.mark.parametrize(
    ("requirements", "expected"),
    [
        ([], ()),
        (["other<1", "foo-bar-baz<1; python_version < '3.9'"], ()),
        (["foo.bar"], (SpecifierSet(),)),
        (["foo-bar>=2", "other<1", "Foo_Bar<3"], (SpecifierSet(">=2,<3"),)),
        (["foo-bar<3; extra == 'x'"], (BELOW_3,)),
        (
            [
                "foo-bar<3; python_version < '3.9'",
                "FOO-BAR[y]>=2; python_version >= '3.9'",
            ],
            (BELOW_3, FROM_2),
        ),
        # One that always applies does so where a marked one does as well.
        (["foo-bar<3; extra == 'x'", "foo-bar>=2"], (FROM_2,)),
        # Lines that cannot be read and are, or may be, about the target.
        (["foo-bar<3", "foo-bar (>dev)"], None),
        (["Foo_Bar(>=1.0.*)"], None),
        (["foo.bar >= 1.0 <2"], None),
        (["FOO--bar-(<3)"], None),
        ([" foo-bar (<3); no_such_marker == '1'"], None),
        ([">=1.0"], None),
        ([""], None),
        # The same about another package.
        (["foo (>dev)", "foo-bar<3"], (BELOW_3,)),
        (["foo-bar<3", "foo-bar-baz (>dev)"], (BELOW_3,)),
        (["other >= 1.0 <2"], ()),
    ],
)
def test_ranges_in_requirements(
    requirements: list[str], expected: tuple[SpecifierSet, ...] | None
):
    assert _ranges_in_requirements(requirements, "foo-bar") == expected


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        ([], ()),
        ([(BELOW_3, False)], (BELOW_3,)),
        ([(BELOW_3, True)], (BELOW_3,)),
        # Without a marker, they apply together.
        ([(BELOW_3, False), (FROM_2, False)], (SpecifierSet(">=2,<3"),)),
        ([(BELOW_3, True), (FROM_2, True)], (BELOW_3, FROM_2)),
        ([(BELOW_3, True), (FROM_2, False)], (FROM_2,)),
        ([(SpecifierSet(), False), (BELOW_3, True)], (SpecifierSet(),)),
    ],
)
def test_ranges_in_force(
    lines: list[tuple[SpecifierSet, bool]], expected: tuple[SpecifierSet, ...]
):
    assert _ranges_in_force(lines) == expected


@pytest.mark.parametrize(
    ("lock_doc", "expected"),
    [
        ({}, []),
        ({"package": [DEMO, A_NEEDS_FOO, LOCKED_FOO]}, [SERVED_A]),
        # Nothing leads to a from the project, or only behind a marker.
        ({"package": [{**DEMO, "dependencies": []}, A_NEEDS_FOO, LOCKED_FOO]}, []),
        (
            {
                "package": [
                    {**DEMO, "dependencies": [{**A, "marker": WIN}]},
                    A_NEEDS_FOO,
                    LOCKED_FOO,
                ]
            },
            [],
        ),
        (
            {
                "package": [
                    DEMO,
                    {**A_NEEDS_FOO, "dependencies": [{**FOO, "marker": WIN}]},
                    LOCKED_FOO,
                ]
            },
            [],
        ),
        # The project and a workspace member, with their declared ranges.
        (
            {
                "manifest": {"members": ["demo", "Mem_ber"]},
                "package": [
                    {
                        "name": "demo",
                        "source": {"virtual": "."},
                        "dependencies": [FOO],
                        "metadata": {"requires-dist": [{**FOO, "specifier": "<3"}]},
                    },
                    {
                        "name": "mem-ber",
                        "source": {"editable": "packages/member"},
                        "dependencies": [FOO],
                        "metadata": {"requires-dist": [{**FOO, "specifier": ">=2"}]},
                    },
                    LOCKED_FOO,
                ],
            },
            [Consumer("demo", (BELOW_3,), None), Consumer("mem-ber", (FROM_2,), None)],
        ),
        # Extras and groups of the project count, unless some conflict.
        (
            {
                "package": [
                    {
                        "name": "demo",
                        "source": {"virtual": "."},
                        "optional-dependencies": {"x": [A]},
                        "dev-dependencies": {"dev": [FOO]},
                        "metadata": {
                            "requires-dev": {"dev": [{**FOO, "specifier": "<3"}]}
                        },
                    },
                    A_NEEDS_FOO,
                    LOCKED_FOO,
                ]
            },
            [Consumer("demo", (BELOW_3,), None), SERVED_A],
        ),
        (
            {
                "conflicts": [[{"package": "demo", "extra": "x"}]],
                "package": [
                    {
                        "name": "demo",
                        "source": {"virtual": "."},
                        "optional-dependencies": {"x": [A]},
                        "dev-dependencies": {"dev": [FOO]},
                        "metadata": {
                            "requires-dev": {"dev": [{**FOO, "specifier": "<3"}]}
                        },
                    },
                    A_NEEDS_FOO,
                    LOCKED_FOO,
                ],
            },
            [],
        ),
        # Without [project], uv.lock has the groups in the manifest.
        (
            {
                "manifest": {
                    "dependency-groups": {"dev": [A, {**FOO, "specifier": "<3"}]}
                },
                "package": [A_NEEDS_FOO, LOCKED_FOO],
            },
            [SERVED_A, Consumer("(dependency-groups)", (BELOW_3,), None)],
        ),
        (
            {
                "conflicts": [[{"group": "dev"}]],
                "manifest": {"dependency-groups": {"dev": [A]}},
                "package": [A_NEEDS_FOO, LOCKED_FOO],
            },
            [],
        ),
        # Another override replaces the ranges, unless it is of another package.
        (
            {
                "manifest": {"overrides": [B, {"name": "FOO", "specifier": ">=1"}]},
                "package": [DEMO, A_NEEDS_FOO, LOCKED_FOO],
            },
            [],
        ),
        (
            {
                "manifest": {"overrides": [B], "constraints": [FOO]},
                "package": [DEMO, A_NEEDS_FOO, LOCKED_FOO],
            },
            [SERVED_A],
        ),
        (
            {
                "manifest": {
                    "dependency-metadata": [{**A, "requires-dist": ["foo<3"]}]
                },
                "package": [DEMO, A_NEEDS_FOO, LOCKED_FOO],
            },
            [Consumer("a", (BELOW_3,), None)],
        ),
    ],
)
def test_find_consumers(lock_doc: Table, expected: list[Consumer]):
    assert find_consumers(lock_doc, "Foo") == expected


@pytest.mark.parametrize(
    ("manifest", "expected"),
    [
        (
            {"dependency-groups": {"dev": [FOO]}},
            {
                "name": "(dependency-groups)",
                "source": {"virtual": "."},
                "dev-dependencies": {"dev": [FOO]},
                "metadata": {"requires-dev": {"dev": [FOO]}},
            },
        ),
        (
            {},
            {
                "name": "(dependency-groups)",
                "source": {"virtual": "."},
                "dev-dependencies": {},
                "metadata": {"requires-dev": {}},
            },
        ),
    ],
)
def test_project_groups(manifest: Table, expected: Table):
    assert _project_groups(manifest) == expected


@pytest.mark.parametrize(
    ("packages", "roots", "grouped", "expected"),
    [
        ([DEMO, A_NEEDS_FOO, LOCKED_FOO, B], {0}, set(), {(0, ""), (1, ""), (2, "")}),
        ([DEMO, A_NEEDS_FOO, LOCKED_FOO], set(), set(), set()),
        # An edge to a package that is not locked leads nowhere.
        ([DEMO], {0}, set(), {(0, "")}),
        (
            [{**DEMO, "dependencies": [{**A, "marker": WIN}]}, A_NEEDS_FOO],
            {0},
            set(),
            {(0, "")},
        ),
        # A cycle comes to an end.
        (
            [{**DEMO, "dependencies": [A]}, {**A, "dependencies": [A, B]}, B],
            {0},
            set(),
            {(0, ""), (1, ""), (2, "")},
        ),
        # The extras that an edge names are installed too, and no others.
        (
            [
                {**DEMO, "dependencies": [{**A, "extra": ["x"]}]},
                {**A, "optional-dependencies": {"x": [B], "y": [FOO]}},
                B,
                FOO,
            ],
            {0},
            set(),
            {(0, ""), (1, ""), (1, "x"), (2, "")},
        ),
        # An edge names a version where several are locked.
        (
            [
                {**DEMO, "dependencies": [{**A, "version": "2.0"}]},
                {**A, "version": "1.0"},
                {**A, "version": "2.0"},
            ],
            {0},
            set(),
            {(0, ""), (2, "")},
        ),
        (
            [DEMO, {**A, "version": "1.0"}, {**A, "version": "2.0"}],
            {0},
            set(),
            {(0, ""), (1, ""), (2, "")},
        ),
        # The extras and groups of the project, where they count.
        (
            [
                {
                    "name": "demo",
                    "optional-dependencies": {"x": [A], "y": []},
                    "dev-dependencies": {"dev": [B]},
                },
                A,
                B,
            ],
            {0},
            {0},
            {(0, ""), (0, "x"), (0, "y"), (1, ""), (2, "")},
        ),
        (
            [
                {
                    "name": "demo",
                    "optional-dependencies": {"x": [A]},
                    "dev-dependencies": {"dev": [B]},
                },
                A,
                B,
            ],
            {0},
            set(),
            {(0, "")},
        ),
    ],
)
def test_reached(
    packages: list[Table],
    roots: set[int],
    grouped: set[int],
    expected: set[tuple[int, str]],
):
    assert _reached(packages, roots, grouped) == expected


@pytest.mark.parametrize(
    ("package", "extra", "with_groups", "expected"),
    [
        (
            {
                "dependencies": [A, {**B, "marker": WIN}],
                "optional-dependencies": {"x": [{**A, "marker": WIN}, FOO]},
                "dev-dependencies": {"dev": [B], "lint": [{**A, "marker": WIN}]},
            },
            "",
            False,
            [A],
        ),
        (
            {
                "dependencies": [A, {**B, "marker": WIN}],
                "optional-dependencies": {"x": [{**A, "marker": WIN}, FOO]},
                "dev-dependencies": {"dev": [B], "lint": [{**A, "marker": WIN}]},
            },
            "",
            True,
            [A, B],
        ),
        # An extra has its own list, whatever else counts.
        (
            {
                "dependencies": [A],
                "optional-dependencies": {"x": [{**A, "marker": WIN}, FOO]},
                "dev-dependencies": {"dev": [B]},
            },
            "x",
            True,
            [FOO],
        ),
        ({"dependencies": [A]}, "x", False, []),
        ({}, "", True, []),
    ],
)
def test_plain_edges(
    package: Table, extra: str, with_groups: bool, expected: list[Table]
):
    assert _plain_edges(package, extra, with_groups=with_groups) == expected


@pytest.mark.parametrize(
    ("groups", "expected"),
    [({"dev": [A, B], "empty": [], "lint": [A]}, [A, B, A]), ({}, [])],
)
def test_in_groups(groups: Table, expected: list[Table]):
    assert _in_groups(groups) == expected


@pytest.mark.parametrize(
    ("named", "package", "expected"),
    [
        ({**A, "version": "1.0"}, {**A, "version": "1.0"}, True),
        ({**A, "version": "1.0"}, {**A, "version": "2.0"}, False),
        (A, {**A, "version": "2.0"}, True),
        ({**A, "version": "1.0"}, A, False),
        (A, A, True),
    ],
)
def test_is_of_version(named: Table, package: Table, expected: bool):
    assert _is_of_version(named, package) == expected


@pytest.mark.parametrize(
    ("package", "manifest", "with_groups", "expected"),
    [
        # What the project gives comes before what a package declares.
        (
            {**A, "metadata": {"requires-dist": [{**FOO, "specifier": ">=2"}]}},
            {"dependency-metadata": [{**A, "requires-dist": ["foo<3", "b"]}]},
            False,
            Consumer("a", (BELOW_3,), None),
        ),
        (
            {**A, "wheels": [WHEEL]},
            {"dependency-metadata": [{**A, "requires-dist": ["foo (>dev)"]}]},
            False,
            Consumer("a", None, None),
        ),
        (
            {**A, "metadata": {"requires-dev": {"dev": [{**FOO, "specifier": "<3"}]}}},
            {},
            True,
            Consumer("a", (BELOW_3,), None),
        ),
        (
            {**A, "metadata": {"requires-dev": {"dev": [{**FOO, "specifier": "<3"}]}}},
            {},
            False,
            Consumer("a", (), None),
        ),
        (
            {"name": "A", "wheels": [WHEEL]},
            {"dependency-metadata": [{**B, "requires-dist": ["foo<3"]}]},
            False,
            Consumer("A", None, "https://x/a-1.0.whl.metadata"),
        ),
        # A package from source has no metadata to download.
        (A, {}, False, Consumer("a", None, None)),
    ],
)
def test_consumer(
    package: Table, manifest: Table, with_groups: bool, expected: Consumer
):
    assert _consumer(package, manifest, "foo", with_groups=with_groups) == expected


@pytest.mark.parametrize(
    ("package", "manifest", "expected"),
    [
        (
            {**A, "version": "1.0"},
            {
                "dependency-metadata": [
                    B,
                    {**A, "version": "2.0"},
                    {"name": "A", "version": "1.0", "requires-dist": ["foo"]},
                    A,
                ]
            },
            {"name": "A", "version": "1.0", "requires-dist": ["foo"]},
        ),
        # Without a version, it is for every one.
        ({**A, "version": "1.0"}, {"dependency-metadata": [A]}, A),
        (
            {**A, "version": "1.0"},
            {"dependency-metadata": [{**A, "version": "2.0"}]},
            None,
        ),
        ({**A, "version": "1.0"}, {}, None),
    ],
)
def test_given_metadata(package: Table, manifest: Table, expected: Table | None):
    assert _given_metadata(package, manifest) == expected


@pytest.mark.parametrize(
    ("metadata", "with_groups", "expected"),
    [
        (
            {
                "requires-dist": [
                    {**B, "specifier": "<1"},
                    {"name": "Foo", "specifier": "<3"},
                ],
                "requires-dev": {"dev": [{**FOO, "specifier": ">=2"}], "lint": [B]},
            },
            False,
            (BELOW_3,),
        ),
        (
            {
                "requires-dist": [{**FOO, "specifier": "<3"}],
                "requires-dev": {"dev": [{**FOO, "specifier": ">=2"}], "lint": [B]},
            },
            True,
            (SpecifierSet(">=2,<3"),),
        ),
        ({"requires-dist": [FOO]}, False, (SpecifierSet(),)),
        (
            {
                "requires-dist": [
                    {**FOO, "specifier": "<3", "marker": "extra == 'x'"},
                    {**FOO, "specifier": ">=2", "marker": "extra == 'y'"},
                ]
            },
            False,
            (BELOW_3, FROM_2),
        ),
        ({"requires-dist": [B]}, True, ()),
        ({}, True, ()),
        # One that cannot be read leaves them unknown, unless about another.
        (
            {
                "requires-dist": [
                    {**FOO, "specifier": "<3"},
                    {**FOO, "specifier": "x"},
                ]
            },
            False,
            None,
        ),
        (
            {"requires-dist": [{**FOO, "specifier": "<3"}, {**B, "specifier": "x"}]},
            False,
            (BELOW_3,),
        ),
    ],
)
def test_recorded_ranges(
    metadata: Table, with_groups: bool, expected: tuple[SpecifierSet, ...] | None
):
    assert _recorded_ranges(metadata, "foo", with_groups=with_groups) == expected


@pytest.mark.parametrize(
    ("package", "expected"),
    [
        (
            {
                "wheels": [
                    {"path": "a.whl"},
                    {"url": "http://x/1.whl"},
                    {"url": "https://x/2.whl"},
                    {"url": "https://x/3.whl"},
                ]
            },
            "https://x/2.whl.metadata",
        ),
        ({"wheels": [{"path": "a.whl"}, {"url": "http://x/1.whl"}]}, None),
        ({"wheels": [{"url": "file:///x/1.whl"}]}, None),
        ({"wheels": []}, None),
        ({"sdist": {"url": "https://x/a.tar.gz"}}, None),
    ],
)
def test_metadata_url(package: Table, expected: str | None):
    assert _metadata_url(package) == expected


@pytest.mark.parametrize(
    ("beyond", "consumers", "expected"),
    [
        # uv.lock has the ranges of local packages. Each of those may rule out
        # more, and once nothing is left, there is nothing to be read.
        (
            [PAST_3, PAST_4],
            [SERVED_A, Consumer("local", (BELOW_3,), None)],
            ([], []),
        ),
        (
            [PAST_3, PAST_4],
            [
                SERVED_A,
                Consumer("local", (SpecifierSet("<4"),), None),
                Consumer("source", None, None),
            ],
            ([PAST_3], [SERVED_A, Consumer("source", None, None)]),
        ),
        (
            [PAST_4, SpecifierSet("==2.5")],
            [
                Consumer("one", (BELOW_3,), None),
                Consumer("two", (SpecifierSet("!=2.5"),), None),
                SERVED_A,
            ],
            ([], []),
        ),
        # A package that puts no range on the target limits nothing.
        (
            [PAST_3],
            [Consumer("free", (SpecifierSet(),), None), Consumer("none", (), None)],
            ([PAST_3], []),
        ),
        ([PAST_3], [], ([PAST_3], [])),
        ([], [SERVED_A], ([], [])),
    ],
)
def test_settle_locally(
    beyond: list[SpecifierSet],
    consumers: list[Consumer],
    expected: tuple[list[SpecifierSet], list[Consumer]],
):
    assert settle_locally(beyond, consumers) == expected


@pytest.mark.parametrize(
    ("override", "expected"),
    [
        ({"name": "Foo_Bar", "specifier": ">=1"}, True),
        ({"name": "foo"}, False),
        ({"name": "foo-bar-baz"}, False),
        ({"package": A, "dependencies": [B, {"name": "Foo.Bar"}]}, True),
        ({"package": A, "dependencies": [B]}, False),
        # The package that an override is scoped to is not what it sets.
        ({"package": {"name": "foo-bar"}, "dependencies": [B]}, False),
        ({"package": {"name": "foo-bar"}}, False),
    ],
)
def test_mentions(override: Table, expected: bool):
    assert _mentions(override, "foo-bar") == expected


@pytest.mark.parametrize(
    ("package", "expected"),
    [
        ({"source": {"virtual": "."}}, True),
        ({"source": {"editable": "."}}, True),
        ({"source": {"editable": "../demo"}}, False),
        ({"source": {"virtual": ".."}}, False),
        ({"source": {"directory": "."}}, False),
        ({"source": {"registry": "."}}, False),
        ({}, False),
    ],
)
def test_is_project(package: Table, expected: bool):
    assert _is_project(package) == expected


@pytest.mark.parametrize(
    ("named", "expected"),
    [
        # As PEP 503 normalises names.
        ({"name": "Foo-_.Bar"}, "foo-bar"),
        ({"name": "foo2"}, "foo2"),
        ({"name": 3}, ""),
        ({}, ""),
    ],
)
def test_name(named: Table, expected: str):
    assert _name(named) == expected
