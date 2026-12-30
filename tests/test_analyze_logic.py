import pytest
from packaging.requirements import Requirement
from packaging.version import Version

from uv_override_prune.analyze_logic import (
    Result,
    classify,
    duplicate_indexes,
    find_resolved_versions,
    is_same_requirement,
    is_scoped,
    is_supported,
    join_versions,
    judge_unlocked,
)
from uv_override_prune.lock_logic import Table

V08, V09, V10 = Version("0.8"), Version("0.9"), Version("0.10")
V1, V19, V110, V2 = Version("1.0"), Version("1.9"), Version("1.10"), Version("2.0")


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        ('{ package = { name = "foo" }, dependencies = ["bar>=1"] }', True),
        ('{package={name="foo"},dependencies=[]}', True),
        ("foo", False),
        ("foo[a]>=1.0", False),
        ("foo; python_version < '3'", False),
        ("", False),
    ],
)
def test_is_scoped(entry: str, expected: bool):
    assert is_scoped(entry) == expected


@pytest.mark.parametrize(
    ("req", "expected"),
    [
        (Requirement("foo>=1.0"), True),
        (Requirement("foo>1.0"), True),
        (Requirement("foo<=2.0"), True),
        (Requirement("foo<2.0"), True),
        (Requirement("foo==1.5"), True),
        (Requirement("foo==1.*"), True),
        (Requirement("foo~=1.0"), True),
        (Requirement("foo!=1.5"), True),
        (Requirement("foo[a]>=1.0,<2,!=1.5"), True),
        (Requirement("foo===1.5"), False),
        (Requirement("foo>=1.0,===1.5"), False),
        # Without a specifier, any version is allowed.
        (Requirement("foo"), False),
        (Requirement("foo[a]"), False),
        (Requirement("foo @ https://example.com/package.whl"), False),
    ],
)
def test_is_supported(req: Requirement, expected: bool):
    assert is_supported(req) == expected


@pytest.mark.parametrize(
    ("req", "needs_build", "expected"),
    [
        (Requirement("idna>=3,<4"), False, None),
        (Requirement("idna>=3"), True, Result("skip", "(dynamic-metadata)")),
        (
            Requirement("idna>=3; python_version >= '3'"),
            False,
            Result("skip", "(has-marker)"),
        ),
        (Requirement("idna===3"), False, Result("skip", "(unsupported-specifier)")),
        (Requirement("idna"), False, Result("skip", "(unsupported-specifier)")),
        # The first that holds is the one that is told.
        (
            Requirement("idna===3; python_version >= '3'"),
            True,
            Result("skip", "(unsupported-specifier)"),
        ),
        (
            Requirement("idna>=3; python_version >= '3'"),
            True,
            Result("skip", "(has-marker)"),
        ),
    ],
)
def test_judge_unlocked(req: Requirement, needs_build: bool, expected: Result | None):
    assert judge_unlocked(req, needs_build=needs_build) == expected


@pytest.mark.parametrize(
    ("raw", "req", "expected"),
    [
        ("click>=8.0", Requirement("click>=8.0"), True),
        ("Click >= 8.0.0", Requirement("click>=8.0"), True),
        ("some_Package>=1", Requirement("some-package>=1"), True),
        ("foo[b,a]>=1", Requirement("foo[a,b]>=1"), True),
        ("foo<2,>=1", Requirement("foo>=1,<2"), True),
        (
            'foo>=1;python_version>="3.10"',
            Requirement("foo>=1; python_version >= '3.10'"),
            True,
        ),
        ("click>=8.1", Requirement("click>=8.0"), False),
        ("click>8.0", Requirement("click>=8.0"), False),
        ("click-extra>=8.0", Requirement("click>=8.0"), False),
        ("click[a]>=8.0", Requirement("click>=8.0"), False),
        ("click>=8.0; python_version >= '3'", Requirement("click>=8.0"), False),
        # How many parts the version has matters to `~=`.
        ("click~=8.0.0", Requirement("click~=8.0"), False),
        ("not a valid req", Requirement("click>=8.0"), False),
        ("", Requirement("click>=8.0"), False),
    ],
)
def test_is_same_requirement(raw: str, req: Requirement, expected: bool):
    assert is_same_requirement(raw, req) == expected


@pytest.mark.parametrize(
    ("entries", "expected"),
    [
        ([], frozenset()),
        (["foo>=1.0"], frozenset()),
        (["foo>=1.0", "foo>=1.0"], frozenset({1})),
        (["click>=8.0", "Click >= 8.0.0"], frozenset({1})),
        (["foo>=1.0", "bar>=1.0", "foo>=1.0", "Foo>=1"], frozenset({2, 3})),
        (["foo>=1.0", "bar>=2", "bar>=2.0", "foo>=1"], frozenset({2, 3})),
        (["foo[a,b]>=1", "foo[b,a]>=1.0"], frozenset({1})),
        (
            ["foo>=1; python_version >= '3'", 'foo>=1.0;python_version>="3"'],
            frozenset({1}),
        ),
        # Each asks for something else.
        (
            [
                "foo>=1.0",
                "foo>=1.1",
                "foo>1.0",
                "foo[a]>=1.0",
                "foo>=1.0; python_version >= '3'",
                "other-foo>=1.0",
            ],
            frozenset(),
        ),
        # What cannot be read restates nothing.
        (["not a valid req", "not a valid req"], frozenset()),
        (["not a valid req", "foo>=1", "foo>=1"], frozenset({2})),
        (["{ package = 'x' }", "{ package = 'x' }"], frozenset()),
    ],
)
def test_duplicate_indexes(entries: list[str], expected: frozenset[int]):
    assert duplicate_indexes(entries) == expected


@pytest.mark.parametrize(
    ("req", "resolved", "installed", "missing", "expected"),
    [
        # What is resolved satisfies the entry or not, on either side of it.
        (Requirement("foo>=1.9"), [V19], [], [], Result("prune", "1.9")),
        (Requirement("foo>=1.9"), [V110], [], [], Result("prune", "1.10")),
        (Requirement("foo>=1.10"), [V19], [], [], Result("keep", "1.9")),
        (Requirement("foo>1.9"), [V19], [], [], Result("keep", "1.9")),
        (Requirement("foo<2"), [V2], [], [], Result("keep", "2.0")),
        # A pre-release counts like any other version.
        (
            Requirement("foo>=1.0"),
            [Version("2.0rc1")],
            [],
            [],
            Result("prune", "2.0rc1"),
        ),
        (
            Requirement("foo>=2.0"),
            [Version("2.0rc1")],
            [],
            [],
            Result("keep", "2.0rc1"),
        ),
        # Nothing depends on the package.
        (Requirement("foo>=1"), [], [], [], Result("prune", "(unused)")),
        (Requirement("foo>=1"), [], [V1], ["x"], Result("prune", "(unused)")),
        # Every fork has to satisfy it, and those that do not are told.
        (
            Requirement("foo>=1"),
            [V2, V19, V110, V2],
            [],
            [],
            Result("prune", "1.9, 1.10, 2.0"),
        ),
        (
            Requirement("foo>=1.10"),
            [V2, V19, V08, V19],
            [],
            [],
            Result("keep", "0.8, 1.9"),
        ),
        # Pruning would lower one end of what is locked now.
        (
            Requirement("foo>=0.9"),
            [V1],
            [V2],
            [],
            Result("prune", "2.0 -> 1.0 (downgrade)"),
        ),
        (
            Requirement("foo>=0.9"),
            [V09, V2],
            [V2, V10],
            [],
            Result("prune", "0.10, 2.0 -> 0.9, 2.0 (downgrade)"),
        ),
        (
            Requirement("foo>=0.9"),
            [V1, V19],
            [V1, V2],
            [],
            Result("prune", "1.0, 2.0 -> 1.0, 1.9 (downgrade)"),
        ),
        (Requirement("foo>=0.9"), [V2], [V2], [], Result("prune", "2.0")),
        (Requirement("foo>=0.9"), [V2], [V1], [], Result("prune", "2.0")),
        (Requirement("foo>=0.9"), [V08], [V2], [], Result("keep", "0.8")),
        # Removing the entry would remove what its extras install.
        (
            Requirement("foo[x,y]>=1"),
            [V1],
            [V1],
            ["x", "y"],
            Result("keep", "1.0 (adds the extra x, y)"),
        ),
        (
            Requirement("foo[x]>=1"),
            [V1],
            [V2],
            ["x"],
            Result("keep", "2.0 -> 1.0 (downgrade) (adds the extra x)"),
        ),
        (Requirement("foo[x]>=1"), [V08], [], ["x"], Result("keep", "0.8")),
        # One of the versions is not known.
        (
            Requirement("foo>=1"),
            None,
            [V1],
            [],
            Result("skip", "(dynamic-metadata)"),
        ),
        (
            Requirement("foo[x]>=1"),
            [V08],
            None,
            ["x"],
            Result("skip", "(dynamic-metadata)"),
        ),
        (Requirement("foo>=1"), [], None, [], Result("skip", "(dynamic-metadata)")),
    ],
)
def test_classify(
    req: Requirement,
    resolved: list[Version] | None,
    installed: list[Version] | None,
    missing: list[str],
    expected: Result,
):
    assert classify(req, resolved, installed, missing) == expected


@pytest.mark.parametrize(
    ("versions", "expected"),
    [
        ([], ""),
        ([V1], "1.0"),
        # By their numbers, not by their text.
        ([V2, V110, V19], "1.9, 1.10, 2.0"),
        ([V2, V1, V2], "1.0, 2.0"),
        ([V1, Version("1.0rc1"), Version("1!0.1")], "1.0rc1, 1.0, 1!0.1"),
    ],
)
def test_join_versions(versions: list[Version], expected: str):
    assert join_versions(versions) == expected


@pytest.mark.parametrize(
    ("lock_doc", "pkg", "expected"),
    [
        (
            {
                "package": [
                    {"name": "foo", "version": "2.0"},
                    {"name": "foo-bar", "version": "3.0"},
                    {"name": "foo", "version": "1.9"},
                    {"name": "foo", "version": "1.9"},
                ]
            },
            "foo",
            [V2, V19, V19],
        ),
        # PEP 503 makes these one name.
        ({"package": [{"name": "ruamel-yaml", "version": "1"}]}, "Ruamel.YAML", [V1]),
        ({"package": [{"name": "Flask_Login", "version": "1"}]}, "flask-login", [V1]),
        ({"package": [{"name": "foo", "version": "1.0"}]}, "bar", []),
        ({}, "foo", []),
        # uv.lock has no version for a local package that declares it dynamic.
        ({"package": [{"name": "foo", "source": {"editable": "a"}}]}, "foo", None),
        (
            {"package": [{"name": "foo", "version": "1.0"}, {"name": "foo"}]},
            "foo",
            None,
        ),
        (
            {"package": [{"name": "foo", "version": "1.0"}, {"name": "bar"}]},
            "foo",
            [V1],
        ),
        ({"package": [{"name": "foo", "version": "one"}]}, "foo", None),
        ({"package": [{"version": "1.0"}, {"name": 3, "version": "1.0"}]}, "3", []),
    ],
)
def test_find_resolved_versions(
    lock_doc: Table, pkg: str, expected: list[Version] | None
):
    assert find_resolved_versions(lock_doc, pkg) == expected
