import pytest
from packaging.requirements import Requirement
from packaging.version import Version

from uv_override_prune.analyze_logic import Result
from uv_override_prune.lock_logic import Table
from uv_override_prune.scope_logic import (
    Scope,
    _edges,
    _same,
    _scoped_to,
    combine,
    depends,
    is_in_force,
    judge_unused,
    missing_extras,
    read_entries,
    read_entry,
    read_scope,
)

V1 = Version("1.0")
ANYIO, H11 = Requirement("anyio>=4.0"), Requirement("h11[x]!=1.*")

ONE = {"name": "foo-bar", "version": "1.0"}
TWO = {"name": "foo-bar", "version": "2.0"}
# uv.lock has no version for a local package that declares it dynamic.
DYNAMIC = {"name": "foo-bar", "source": {"editable": "packages/foo"}}
OTHER = {"name": "foo", "version": "3.0"}
LONGER = {"name": "foo-bar-baz", "version": "3.0"}


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        (
            '{ package = { name = "httpx" }, dependencies = ["anyio>=4.0"] }',
            Scope("httpx", None, (ANYIO,)),
        ),
        (
            (
                "{package={name='httpx',version='1.0'},"
                "dependencies=['anyio>=4.0','h11[x]!=1.*']}"
            ),
            Scope("httpx", V1, (ANYIO, H11)),
        ),
        (
            "{ dependencies = [], package = { version = '1.0.0rc1', name = 'x' } }",
            Scope("x", Version("1.0rc1"), ()),
        ),
        # TOML lets an array span lines.
        (
            "{ package = { name = 'x' }, dependencies = [\n  'anyio>=4.0',\n] }",
            Scope("x", None, (ANYIO,)),
        ),
        ("{", None),
        ("{}", None),
        ("{ package = { name = 'x' } }", None),
        ("{ package = 'x', dependencies = [] }", None),
        ("{ package = { version = '1' }, dependencies = [] }", None),
        ("{ package = { name = '' }, dependencies = [] }", None),
        ("{ package = { name = 1 }, dependencies = [] }", None),
        ("{ package = { name = 'x', name = 'y' }, dependencies = [] }", None),
        ("{ package = { name = 'x', version = 'one' }, dependencies = [] }", None),
        ("{ package = { name = 'x', version = 1 }, dependencies = [] }", None),
        ("{ package = { name = 'x' }, dependencies = 'anyio>=4' }", None),
        ("{ package = { name = 'x' }, dependencies = { a = 1 } }", None),
        # One of the requirements cannot be read.
        ("{ package = { name = 'x' }, dependencies = ['anyio>=4', 1] }", None),
        ("{ package = { name = 'x' }, dependencies = ['anyio>=4', 'a b'] }", None),
        # A table of tables is shown the way Python writes it.
        ("{'package': {'name': 'x'}, 'dependencies': []}", None),
    ],
)
def test_read_scope(entry: str, expected: Scope | None):
    assert read_scope(entry) == expected


@pytest.mark.parametrize(
    ("entry", "needs_build", "expected"),
    [
        ("anyio>=4.0", False, ANYIO),
        ("anyio>=4.0", True, Result("skip", "(dynamic-metadata)")),
        ("idna===3", False, Result("skip", "(unsupported-specifier)")),
        ("idna>=3; python_version >= '3.9'", False, Result("skip", "(has-marker)")),
        ("not a requirement", False, Result("error", "parse error")),
        ("not a requirement", True, Result("error", "parse error")),
        ("", False, Result("error", "parse error")),
        ("{}", False, Result("skip", "(scoped)")),
        ("{}", True, Result("skip", "(scoped)")),
        (
            "{ package = { name = 'x' }, dependencies = ['anyio>=4.0'] }",
            False,
            Scope("x", None, (ANYIO,)),
        ),
        (
            "{ package = { name = 'x' }, dependencies = ['anyio>=4.0'] }",
            True,
            Result("skip", "(dynamic-metadata)"),
        ),
        (
            "{ package = { name = 'x' }, dependencies = [] }",
            True,
            Scope("x", None, ()),
        ),
        # The first of its requirements that no lock could judge is told.
        (
            (
                "{ package = { name = 'x' }, dependencies = "
                "['anyio>=4.0', 'a>=1; python_version > \"3\"', 'b===1'] }"
            ),
            False,
            Result("skip", "(has-marker)"),
        ),
    ],
)
def test_read_entry(
    entry: str, needs_build: bool, expected: Requirement | Scope | Result
):
    assert read_entry(entry, needs_build=needs_build) == expected


@pytest.mark.parametrize(
    ("entries", "needs_build", "expected"),
    [
        ([], False, []),
        (
            ["anyio>=4.0", "h11[x]!=1.*", "Anyio >= 4", "anyio>=4.1"],
            False,
            [
                ANYIO,
                H11,
                Result("prune", "(duplicate)"),
                Requirement("anyio>=4.1"),
            ],
        ),
        # A copy is one also where no lock could judge the first.
        (
            ["a===1", "a===1", "b>=1", "b>=1.0"],
            True,
            [
                Result("skip", "(unsupported-specifier)"),
                Result("prune", "(duplicate)"),
                Result("skip", "(dynamic-metadata)"),
                Result("prune", "(duplicate)"),
            ],
        ),
        # What cannot be read, or is scoped to a package, is no copy.
        (
            ["a b", "a b", "{}", "{}"],
            False,
            [
                Result("error", "parse error"),
                Result("error", "parse error"),
                Result("skip", "(scoped)"),
                Result("skip", "(scoped)"),
            ],
        ),
    ],
)
def test_read_entries(
    entries: list[str],
    needs_build: bool,
    expected: list[Requirement | Scope | Result],
):
    assert read_entries(entries, needs_build=needs_build) == expected


@pytest.mark.parametrize(
    ("scope", "lock_doc", "expected"),
    [
        (Scope("Foo.Bar", None, ()), {"package": [OTHER, ONE]}, True),
        (Scope("foo-bar", Version("2"), ()), {"package": [ONE, TWO]}, True),
        (Scope("foo-bar", Version("3.0"), ()), {"package": [ONE, OTHER]}, False),
        (Scope("foo-bar", Version("3.0"), ()), {"package": [DYNAMIC]}, True),
        (Scope("foo-bar", None, ()), {"package": [OTHER, LONGER]}, False),
        (Scope("foo-bar", None, ()), {}, False),
    ],
)
def test_is_in_force(scope: Scope, lock_doc: Table, expected: bool):
    assert is_in_force(scope, lock_doc) == expected


@pytest.mark.parametrize(
    ("scope", "lock_doc", "installed", "expected"),
    [
        (Scope("foo-bar", None, ()), {"package": [ONE]}, {"package": [ONE]}, None),
        (Scope("foo-bar", V1, ()), {"package": [ONE]}, {"package": [DYNAMIC]}, None),
        (
            Scope("foo-bar", V1, ()),
            {"package": [TWO]},
            {"package": [TWO]},
            Result("prune", "(unused)"),
        ),
        (
            Scope("foo-bar", None, ()),
            {"package": [OTHER]},
            {},
            Result("prune", "(unused)"),
        ),
        # The project itself is locked with a placeholder for a dynamic
        # version, which tells nothing about the real one.
        (
            Scope("foo-bar", V1, ()),
            {"package": [{"name": "foo-bar", "version": "0.0.0"}]},
            {"package": [DYNAMIC]},
            Result("skip", "(dynamic-metadata)"),
        ),
    ],
)
def test_judge_unused(
    scope: Scope, lock_doc: Table, installed: Table, expected: Result | None
):
    assert judge_unused(scope, lock_doc, installed) == expected


@pytest.mark.parametrize(
    ("scope", "lock_doc", "expected"),
    [
        (
            Scope("Foo_Bar", None, ()),
            {
                "package": [
                    {**ONE, "dependencies": [{"name": "a"}, {"name": "some-dep"}]}
                ]
            },
            True,
        ),
        (
            Scope("foo-bar", None, ()),
            {
                "package": [
                    {**ONE, "optional-dependencies": {"x": [{"name": "some-dep"}]}}
                ]
            },
            True,
        ),
        (
            Scope("foo-bar", None, ()),
            {"package": [{**ONE, "dev-dependencies": {"d": [{"name": "some-dep"}]}}]},
            True,
        ),
        # A marker still makes it a dependency that the package declares.
        (
            Scope("foo-bar", None, ()),
            {
                "package": [
                    {**ONE, "dependencies": [{"name": "some-dep", "marker": "x"}]}
                ]
            },
            True,
        ),
        (
            Scope("foo-bar", None, ()),
            {"package": [{**ONE, "dependencies": [{"name": "some"}, {"name": 3}]}]},
            False,
        ),
        # Another package needs it.
        (
            Scope("foo-bar", None, ()),
            {"package": [ONE, {**OTHER, "dependencies": [{"name": "some-dep"}]}]},
            False,
        ),
        # Only one of the locked versions needs it.
        (
            Scope("foo-bar", None, ()),
            {"package": [{**ONE, "dependencies": [{"name": "some-dep"}]}, TWO]},
            False,
        ),
        (
            Scope("foo-bar", V1, ()),
            {"package": [{**ONE, "dependencies": [{"name": "some-dep"}]}, TWO]},
            True,
        ),
        (
            Scope("foo-bar", V1, ()),
            {"package": [{**ONE, "dependencies": [{"name": "some-dep"}]}, DYNAMIC]},
            False,
        ),
    ],
)
def test_depends(scope: Scope, lock_doc: Table, expected: bool):
    assert depends(scope, lock_doc, "Some.Dep") == expected


@pytest.mark.parametrize(
    ("req", "lock_doc", "expected"),
    [
        (Requirement("foo>=1"), {}, []),
        (Requirement("foo[b,a]>=1"), {}, ["a", "b"]),
        (
            Requirement("Foo_Bar[http2,Zs.Td,brotli]>=1"),
            {
                "package": [
                    {
                        "name": "a",
                        "dependencies": [
                            {"name": "foo-bar", "extra": ["http2"]},
                            {"name": "other", "extra": ["brotli"]},
                        ],
                    },
                    {
                        "name": "b",
                        "optional-dependencies": {
                            "x": [{"name": "foo-bar", "extra": ["zs-td"]}]
                        },
                    },
                ]
            },
            ["brotli"],
        ),
        (
            Requirement("foo[x,y]>=1"),
            {
                "package": [
                    {
                        "name": "a",
                        "dev-dependencies": {
                            "dev": [{"name": "foo", "extra": ["x", "y"]}]
                        },
                    }
                ]
            },
            [],
        ),
        (
            Requirement("foo[x]>=1"),
            {"package": [{"name": "a", "dependencies": [{"name": "foo"}]}]},
            ["x"],
        ),
    ],
)
def test_missing_extras(req: Requirement, lock_doc: Table, expected: list[str]):
    assert missing_extras(req, lock_doc) == expected


@pytest.mark.parametrize(
    ("judged", "expected"),
    [
        (
            [("a", Result("prune", "1.0")), ("b", Result("prune", "(unused)"))],
            Result("prune", "a 1.0, b (unused)"),
        ),
        # One that is needed keeps the entry, whatever the others are.
        (
            [
                ("a", Result("prune", "1.0")),
                ("b", Result("error", "lock failed")),
                ("c", Result("keep", "2.0")),
                ("d", Result("skip", "(has-marker)")),
                ("e", Result("keep", "3.0")),
            ],
            Result("keep", "c 2.0, e 3.0"),
        ),
        (
            [
                ("a", Result("prune", "1.0")),
                ("b", Result("skip", "(no metadata: x)")),
                ("c", Result("error", "failed")),
            ],
            Result("error", "c failed"),
        ),
        (
            [("a", Result("prune", "1.0")), ("b", Result("skip", "(x)"))],
            Result("skip", "b (x)"),
        ),
        ([], Result("skip", "(scoped)")),
    ],
)
def test_combine(judged: list[tuple[str, Result]], expected: Result):
    assert combine(judged) == expected


@pytest.mark.parametrize(
    ("scope", "lock_doc", "expected"),
    [
        # Without a version, it is for every one of them.
        (
            Scope("FOO_bar", None, ()),
            {"package": [ONE, OTHER, TWO, LONGER, DYNAMIC]},
            [ONE, TWO, DYNAMIC],
        ),
        # A package whose version is not recorded may be the one.
        (
            Scope("foo-bar", Version("1"), ()),
            {"package": [ONE, OTHER, TWO, LONGER, DYNAMIC]},
            [ONE, DYNAMIC],
        ),
        # PEP 440 has these as other versions than 1.0.
        (Scope("foo-bar", Version("1.0rc1"), ()), {"package": [ONE]}, []),
        (Scope("foo-bar", Version("1!1.0"), ()), {"package": [ONE]}, []),
        (Scope("foo-bar", Version("1.0+cpu"), ()), {"package": [ONE]}, []),
        (Scope("foo-bar", Version("1.0.post1"), ()), {"package": [ONE]}, []),
        (Scope("foo-bar", None, ()), {}, []),
    ],
)
def test_scoped_to(scope: Scope, lock_doc: Table, expected: list[Table]):
    assert list(_scoped_to(scope, lock_doc)) == expected


@pytest.mark.parametrize(
    ("package", "expected"),
    [
        (
            {
                "name": "demo",
                "dependencies": [{"name": "a"}, {"name": "b", "marker": "x"}],
                # An extra may have the name of a key of the package.
                "optional-dependencies": {
                    "x": [{"name": "c", "extra": ["y"]}],
                    "dependencies": [{"name": "a"}],
                },
                "dev-dependencies": {"x": [{"name": "d"}], "empty": []},
                # What a package declares is not what it is locked to need.
                "metadata": {"requires-dist": [{"name": "declared"}]},
            },
            [
                {"name": "a"},
                {"name": "b", "marker": "x"},
                {"name": "c", "extra": ["y"]},
                {"name": "a"},
                {"name": "d"},
            ],
        ),
        ({"name": "demo"}, []),
    ],
)
def test_edges(package: Table, expected: list[Table]):
    assert list(_edges(package)) == expected


@pytest.mark.parametrize(
    ("name", "other", "expected"),
    [
        # PEP 503 has any case and any run of `-_.` as the same.
        ("foo-bar", "Foo.Bar", True),
        ("FOO_BAR", "foo-_.bar", True),
        ("foo", "foo", True),
        ("foobar", "foo-bar", False),
        ("foo-bar2", "foo-bar-2", False),
        ("foo", "foo-bar", False),
        ("", "foo", False),
    ],
)
def test_same(name: str, other: str, expected: bool):
    assert _same(name, other) == expected
