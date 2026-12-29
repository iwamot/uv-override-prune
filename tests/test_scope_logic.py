"""Scoped overrides, against small locks written out here."""

from copy import deepcopy
from itertools import product

import tomlkit
from enumeration import sequences
from packaging.requirements import Requirement
from packaging.version import Version

from uv_override_prune.analyze_logic import Result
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
    read_entry,
    read_scope,
)

SPELLINGS = ["foo-bar", "Foo.Bar", "FOO_BAR"]
# Where a locked package lists what it depends on.
KINDS = [
    lambda edges: {"dependencies": edges},
    lambda edges: {"optional-dependencies": {"x": edges}},
    lambda edges: {"dev-dependencies": {"dev": edges}},
]


def scope(name: str, version: str | None = None) -> Scope:
    return Scope(name, None if version is None else Version(version), ())


def test_a_scoped_override_is_read_with_its_package_and_requirements():
    requirements = ["anyio>=4.0", "h11[x]!=1.*; python_version >= '3.9'"]
    for listed, version, space in product(
        sequences(requirements, 2), [None, "1.0", "1.0.0rc1"], ["", " "]
    ):
        of = "" if version is None else f', version = "{version}"'
        quoted = ", ".join(f'"{each}"' for each in listed)
        entry = (
            f'{{{space}package = {{name = "httpx"{of}}}, dependencies = [{quoted}]}}'
        )
        assert read_scope(entry) == Scope(
            package="httpx",
            version=None if version is None else Version(version),
            requirements=tuple(map(Requirement, listed)),
        )


def test_a_table_that_is_no_scoped_override_is_not_read():
    for entry in [
        "{",
        "{}",
        '{ package = { name = "x" } }',
        '{ package = "x", dependencies = [] }',
        '{ package = { version = "1" }, dependencies = [] }',
        '{ package = { name = "x", version = "one" }, dependencies = [] }',
        '{ package = { name = "x" }, dependencies = ["not a requirement"] }',
        '{ package = { name = "x" }, dependencies = [1] }',
        "{'package': {'name': 'x'}, 'dependencies': []}",
    ]:
        assert read_scope(entry) is None, entry


# Each row is a requirement and why no lock could judge it, if none could.
REQUIREMENTS = [
    ("anyio>=4.0", None),
    ("h11[x]!=1.*", None),
    ("idna===3", "(unsupported-specifier)"),
    ("sniffio", "(unsupported-specifier)"),
    ("anyio>=4.0; python_version >= '3.9'", "(has-marker)"),
]


def test_an_entry_is_read_unless_no_lock_could_judge_one_of_its_requirements():
    for needs_build in (False, True):
        for entry, reason in REQUIREMENTS:
            reason = reason or ("(dynamic-metadata)" if needs_build else None)
            read = read_entry(entry, needs_build=needs_build)
            assert read == (Result("skip", reason) if reason else Requirement(entry))
        for rows in sequences(REQUIREMENTS, 2):
            listed = ", ".join(f'"{entry}"' for entry, _ in rows)
            table = f'{{ package = {{ name = "httpx" }}, dependencies = [{listed}] }}'
            reasons = [
                reason or ("(dynamic-metadata)" if needs_build else None)
                for _, reason in rows
            ]
            told = [Result("skip", reason) for reason in reasons if reason]
            scope = Scope("httpx", None, tuple(Requirement(e) for e, _ in rows))
            read = read_entry(table, needs_build=needs_build)
            assert read == (told[0] if told else scope), table
        invalid = read_entry("not a requirement", needs_build=needs_build)
        assert invalid == Result("error", "parse error")
        assert read_entry("{}", needs_build=needs_build) == Result("skip", "(scoped)")


def test_a_scope_is_in_force_when_its_package_is_locked_in_its_version():
    packages = [
        {"name": "foo-bar", "version": "1.0"},
        {"name": "foo-bar", "version": "2.0"},
        {"name": "foo", "version": "3.0"},
        {"name": "foo-bar-baz", "version": "3.0"},
    ]
    for locked, name in product(sequences(packages, 2), SPELLINGS):
        lock = {"package": locked}
        versions = {p["version"] for p in locked if p["name"] == "foo-bar"}
        assert is_in_force(scope(name), lock) == bool(versions)
        assert is_in_force(scope(name, "1.0.0"), lock) == ("1.0" in versions)
        assert not is_in_force(scope(name, "3.0"), lock)
    assert not is_in_force(scope("foo"), {})


def test_a_scope_is_for_each_locked_version_that_equals_its_own():
    # Each row is a locked package and which of the versions below it may be,
    # if it is foo-bar at all. No version is every version, and a package that
    # records none may be in any.
    versions = [None, "1.0", "1", "1.0.0-RC.1", "1!1.0", "1.0+cpu", "1.0.post1"]
    rows = [
        ({"name": "foo-bar", "version": "1.0"}, {None, "1.0", "1"}),
        ({"name": "foo-bar", "version": "1.0.0"}, {None, "1.0", "1"}),
        ({"name": "foo-bar", "version": "1.0rc1"}, {None, "1.0.0-RC.1"}),
        ({"name": "foo-bar", "version": "1!1"}, {None, "1!1.0"}),
        ({"name": "foo-bar", "version": "1.0+cpu"}, {None, "1.0+cpu"}),
        ({"name": "foo-bar", "version": "1.0.post1"}, {None, "1.0.post1"}),
        ({"name": "foo-bar", "version": "1.0.1"}, {None}),
        ({"name": "foo-bar", "source": {"editable": "x"}}, set(versions)),
        ({"name": "foo", "version": "1.0"}, set()),
        ({"name": "foo-bar-baz", "source": {"virtual": "."}}, set()),
    ]
    for chosen, version, name in product(sequences(rows, 2), versions, SPELLINGS):
        lock = {"package": [package for package, _ in chosen]}
        before = deepcopy(lock)
        found = list(_scoped_to(scope(name, version), lock))
        assert found == [package for package, may_be in chosen if version in may_be]
        assert lock == before
    assert list(_scoped_to(scope("foo-bar"), {})) == []


def test_a_scope_may_be_for_a_package_whose_version_is_not_recorded():
    # uv.lock has no version for a local package that declares it dynamic.
    member = {"name": "foo-bar", "source": {"editable": "packages/foo"}}
    other = {"name": "foo-bar", "version": "9.0", "dependencies": [{"name": "x"}]}
    for kind, version, name, needed in product(
        KINDS, (None, "0", "1.0"), SPELLINGS, (False, True)
    ):
        of = scope(name, version)
        edges = [{"name": "x"}] if needed else []
        lock = {"package": [other, {**member, **kind(edges)}]}
        assert is_in_force(of, lock)
        assert depends(of, lock, "x") == needed
    assert not is_in_force(scope("foo", "1.0"), {"package": [member]})


def test_a_scope_is_unused_only_when_its_version_is_known_not_to_be_locked():
    # The project itself is locked with a placeholder for a dynamic version,
    # and has none in its own lock.
    dynamic = {"name": "foo-bar", "source": {"virtual": "."}}
    static = dynamic | {"version": "0.0.0"}
    other = {"name": "other", "source": {"virtual": "."}}
    unused, unknown = Result("prune", "(unused)"), Result("skip", "(dynamic-metadata)")
    for name in SPELLINGS:
        for version, locked, before, verdict in [
            (None, [static], [dynamic], None),
            ("0.0.0", [static], [static], None),
            ("1.2", [static], [dynamic], unknown),
            ("1.2", [static], [static], unused),
            ("1.2", [other], [other], unused),
            (None, [other], [], unused),
        ]:
            found = judge_unused(
                scope(name, version), {"package": locked}, {"package": before}
            )
            assert found == verdict, (version, locked, before)


def test_a_package_depends_on_what_each_of_its_locked_versions_lists():
    for kind, name, target in product(KINDS, SPELLINGS, SPELLINGS):
        needs = [{"name": "other"}, {"name": "foo-bar", "marker": "x"}]
        one = {"name": "foo-bar", "version": "1.0", **kind(needs)}
        two = {"name": "foo-bar", "version": "2.0", **kind([{"name": "foo"}])}
        apart = {"name": "apart", "version": "1.0", **kind(needs)}
        assert depends(scope(name), {"package": [one]}, target)
        assert not depends(scope(name), {"package": [two, apart]}, target)
        both = {"package": [one, two]}
        assert not depends(scope(name), both, target)
        assert depends(scope(name, "1"), both, target)
        assert not depends(scope(name, "2"), both, target)


def test_the_edges_of_a_package_are_all_it_lists_in_itself_its_extras_and_groups():
    edges = [
        {"name": "a"},
        {"name": "a", "version": "2.0", "marker": "sys_platform == 'win32'"},
        {"name": "b", "extra": ["x"]},
    ]
    # An extra and a group may have the same name, also one that is a key of
    # the package.
    listings = [
        {},
        *({"x": listed} for listed in sequences(edges, 2)),
        {"x": edges[:1], "dependencies": edges[1:]},
        {"name": edges, "x": [], "y": edges[:1]},
    ]
    for own, extras, groups in product(
        [None, *sequences(edges, 2)], [None, *listings], [None, *listings]
    ):
        package = {
            "name": "demo",
            # What a package declares is not what it is locked to depend on.
            "metadata": {"requires-dist": [{"name": "declared"}]},
        }
        if own is not None:
            package["dependencies"] = own
        if extras is not None:
            package["optional-dependencies"] = extras
        if groups is not None:
            package["dev-dependencies"] = groups
        before = deepcopy(package)
        listed = [own or [], *(extras or {}).values(), *(groups or {}).values()]
        found = list(_edges(package))
        # An edge that is listed twice is there twice, in whichever order.
        assert sorted(map(str, found)) == sorted(
            str(e) for each in listed for e in each
        )
        assert package == before


def test_names_are_the_same_whatever_their_case_and_separators():
    # Each row is one name as PEP 503 normalises it.
    names = [
        ["foo-bar", "Foo.Bar", "FOO_BAR", "foo--bar", "foo-_.bar"],
        ["foobar", "FooBar"],
        ["foo", "FOO"],
        ["foo-bar-baz", "foo.bar_baz"],
        ["foo-bar2"],
        ["foo-bar-2", "foo_bar.2"],
        ["f-oobar"],
    ]
    for one, two in product(names, repeat=2):
        for name, other in product(one, two):
            assert _same(name, other) == (one is two), (name, other)
            # A lock that is read by tomlkit has items for its texts.
            assert _same(tomlkit.item(name), other) == (one is two), (name, other)


def test_the_extras_of_an_entry_are_missing_unless_some_package_asks_for_them():
    extras = ["http2", "Zs.Td", "brotli"]
    for kind, wanted, asked in product(
        KINDS, sequences(extras, 2), sequences(extras, 2)
    ):
        listed = f"[{','.join(wanted)}]" if wanted else ""
        spelled = [extra.lower().replace(".", "-") for extra in asked]
        edges = [{"name": "foo-bar", "extra": [extra]} for extra in spelled]
        lock = {
            "package": [
                {"name": "a", **kind([{"name": "foo-bar"}, *edges])},
                {
                    "name": "b",
                    **kind([{"name": "other", "extra": ["http2", "brotli"]}]),
                },
            ]
        }
        for name in SPELLINGS:
            missing = missing_extras(Requirement(f"{name}{listed}>=1"), lock)
            assert missing == sorted(set(wanted) - set(asked))


def test_a_scoped_override_goes_only_when_all_in_it_would():
    order = ["keep", "error", "skip", "prune"]
    for statuses in sequences(order, 3):
        judged = [(f"p{i}", Result(s, f"v{i}")) for i, s in enumerate(statuses)]
        verdict = combine(judged)
        if not statuses:
            assert verdict == Result("skip", "(scoped)")
            continue
        first = min(statuses, key=order.index)
        told = [f"p{i} v{i}" for i, s in enumerate(statuses) if s == first]
        assert verdict == Result(first, ", ".join(told))
