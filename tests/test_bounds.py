from packaging.specifiers import SpecifierSet

from uv_override_prune.bounds import (
    Consumer,
    find_consumers,
    ranges_beyond,
    ranges_in_metadata,
    still_reachable,
)


def test_declared_ranges_enforce_an_upper_bound_only_when_they_stay_below_it():
    # (entry, ranges of which one is in force, whether they enforce the bound)
    cases = [
        (">=2.1", [""], True),
        (">2.1", [], True),
        ("<3", [], False),
        ("<3", [""], False),
        ("<3", [">=2"], False),
        ("<3", ["<3"], True),
        ("<3", ["<3.0.0,>=2"], True),
        ("<3", ["<=3"], False),
        ("<3", ["<4"], False),
        ("<3", ["<3.0rc1"], False),
        ("<3", ["~=2.0"], True),
        ("<3", ["==2.*"], True),
        ("<3", ["<2", "<3"], True),
        ("<3", ["<2", "<4"], False),
        ("<3.0rc1", ["<3.0rc1"], True),
        ("<3.0rc1", ["<=3.0rc1"], False),
        ("<=2.5", ["<=2.5"], True),
        ("<=2.5", ["<2.6"], False),
        ("==2.5.0", ["==2.5.0"], True),
        ("==2.5.0", ["==2.5.*"], False),
        ("==2.5.0+cpu", ["==2.5.0"], True),
        ("==2.5.*", ["~=2.5.1"], True),
        ("==2.5.*", ["~=2.5"], False),
        ("~=2.1", ["<3"], True),
        ("~=2.1", ["<3.1"], False),
        ("~=2.1.3", ["<2.2"], True),
        ("~=2.1.3", ["<3"], False),
        ("~=1!2.1", ["<1!3"], True),
        ("~=1!2.1", ["<1!4"], False),
        ("<4,<=3.5", ["<4"], False),
        ("<4,<=3.5", ["<3.5"], True),
    ]
    for entry, declared, enforced in cases:
        ranges = [SpecifierSet(r) for r in declared]
        left = still_reachable(ranges, ranges_beyond(SpecifierSet(entry)))
        assert (left == []) == enforced, (entry, declared)


def test_metadata_ranges_cover_every_environment():
    header = "Metadata-Version: 2.1\nName: parent\nVersion: 1.0\n"
    cases = [
        ([], []),
        (["other<1"], []),
        (["Foo_Bar <3,>=1"], ["<3,>=1"]),
        (["foo-bar<3", "foo-bar>=1"], ["<3,>=1"]),
        (["foo-bar<3", "foo-bar<2; python_version < '3.9'"], ["<3"]),
        (["foo-bar<3; extra == 'x'"], ["<3"]),
        (
            ["foo-bar<2; python_version < '3.9'", "foo-bar<3; python_version >= '3.9'"],
            ["<2", "<3"],
        ),
    ]
    for lines, expected in cases:
        text = header + "".join(f"Requires-Dist: {line}\n" for line in lines)
        assert ranges_in_metadata(text, "foo-bar") == tuple(
            SpecifierSet(e) for e in expected
        )


def registry(name, *dependencies, **extra):
    url = f"https://example.com/{name}.whl"
    return {
        "name": name,
        "version": "1.0",
        "source": {"registry": "https://pypi.org/simple"},
        "dependencies": list(dependencies),
        "wheels": [{"url": url}],
        **extra,
    }


def project(*dependencies, requires=(), **extra):
    return {
        "name": "demo",
        "version": "0",
        "source": {"virtual": "."},
        "dependencies": list(dependencies),
        "metadata": {"requires-dist": list(requires)},
        **extra,
    }


def served(name):
    return Consumer(name, None, f"https://example.com/{name}.whl.metadata")


FOO = {"name": "foo"}
A = {"name": "a"}
B = {"name": "b"}
WIN = {"marker": "sys_platform == 'win32'"}


def consumers(*packages, **lock):
    return find_consumers({"package": [*packages, registry("foo")], **lock}, "Foo")


def test_consumers_are_those_reached_without_a_marker():
    assert find_consumers({}, "foo") == []
    chain = [registry("a", B), registry("b", FOO)]
    assert consumers(project(A), *chain) == [served("b")]
    assert consumers(project(A | WIN), *chain) == []
    assert consumers(project(A), registry("a", B | WIN), chain[1]) == []
    assert consumers(project(A), registry("a", FOO | WIN)) == []
    # A dependency cycle ends.
    assert consumers(project(A), registry("a", B), registry("b", A, FOO)) == [
        served("b")
    ]


def test_consumers_follow_the_extras_and_versions_an_edge_names():
    extra = registry("a", **{"optional-dependencies": {"x": [FOO]}})
    assert consumers(project(A), extra) == []
    assert consumers(project(A | {"extra": ["x"]}), extra) == [served("a")]

    old, new = registry("a", FOO), registry("a") | {"version": "2.0"}
    assert consumers(project(A | {"version": "1.0"}), old, new) == [served("a")]
    assert consumers(project(A | {"version": "2.0"}), old, new) == []


def test_project_ranges_come_from_the_lock():
    line = FOO | {"specifier": "<3"}
    expected = [Consumer("demo", (SpecifierSet("<3"),), None)]
    assert consumers(project(FOO, requires=[line, A])) == expected
    # A path dependency records its ranges like the project does.
    local = registry("a", FOO, metadata={"requires-dist": [line]})
    assert consumers(project(A), local) == [Consumer("a", (SpecifierSet("<3"),), None)]
    unbounded = [Consumer("demo", (SpecifierSet(),), None)]
    assert consumers(project(FOO, requires=[FOO])) == unbounded

    member = project(FOO, requires=[line], source={"editable": "../demo"})
    assert consumers(member) == []
    assert consumers(member, manifest={"members": ["demo"]}) == expected


def test_project_extras_and_groups_count_unless_they_conflict():
    line = FOO | {"specifier": "<3"}
    extra = project(
        requires=[line | {"marker": "extra == 'x'"}],
        **{"optional-dependencies": {"x": [FOO]}},
    )
    group = project(
        **{
            "dev-dependencies": {"dev": [FOO]},
            "metadata": {"requires-dev": {"dev": [line]}},
        }
    )
    for package in (extra, group):
        assert consumers(package) == [Consumer("demo", (SpecifierSet("<3"),), None)]
        assert consumers(package, conflicts=[[]]) == []
    assert consumers(manifest={"dependency-groups": {"dev": [line]}}) == [
        Consumer("(dependency-groups)", (SpecifierSet("<3"),), None)
    ]


def test_another_override_of_the_target_replaces_declared_ranges():
    packages = [project(A), registry("a", FOO)]
    scoped = {"package": A, "dependencies": [FOO]}
    for override, expected in [
        (FOO, []),
        (scoped, []),
        (B, [served("a")]),
        (scoped | {"dependencies": [B]}, [served("a")]),
    ]:
        assert consumers(*packages, manifest={"overrides": [override]}) == expected


def test_metadata_location_depends_on_how_the_consumer_is_distributed():
    def only(package, **lock):
        (consumer,) = consumers(project(A), package, **lock)
        return consumer

    unknown = Consumer("a", None, None)
    assert only(registry("a", FOO, wheels=[])) == unknown
    assert only(registry("a", FOO, wheels=[{"path": "a.whl"}])) == unknown
    assert only(registry("a", FOO, wheels=[{"url": "http://x/a.whl"}])) == unknown

    static = {"name": "a", "version": "1.0", "requires-dist": ["foo<3"]}
    for override, expected in [
        (static, Consumer("a", (SpecifierSet("<3"),), None)),
        (static | {"version": "2.0"}, served("a")),
        (static | {"name": "b"}, served("a")),
        ({"name": "a"}, Consumer("a", (), None)),
    ]:
        manifest = {"dependency-metadata": [override]}
        assert only(registry("a", FOO), manifest=manifest) == expected
