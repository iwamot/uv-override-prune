from copy import deepcopy
from itertools import permutations, product

from enumeration import sequences
from packaging.specifiers import Specifier, SpecifierSet
from packaging.version import Version

from uv_override_prune.bounds_logic import (
    Consumer,
    _beyond,
    _consumer,
    _excluded_above,
    _from_next,
    _is_project,
    _mentions,
    _name,
    _ranges_in_force,
    _ranges_in_requirements,
    find_consumers,
    ranges_beyond,
    ranges_in_metadata,
    settle_locally,
    still_reachable,
)

# Every release around the bounds below, with its pre-releases, and one
# release between it and the next.
VERSIONS = [
    Version(f"{epoch}{release}{suffix}")
    for epoch in ("", "1!")
    for release in (
        *("1.9", "2.0", "2.1", "2.1.2", "2.1.3", "2.1.4", "2.2", "2.4"),
        *("2.5", "2.5.1", "2.5.2", "2.6", "2.999", "3.0", "3.1", "3.5", "3.6"),
        *("4.0", "4.1", "5.0"),
    )
    for suffix in (".dev0", "a1", "rc1", "rc2", "", ".0.1")
]
BOUNDS = [
    *("<3", "<3.0rc1", "<=2.5", "==2.5.0", "==2.5.0+cpu", "==2.5.*", "==2.*"),
    *("~=2.1", "~=2.1.3", "~=1!2.1", "<4", "<=3.5", "==1!2.1"),
]
LOWER_BOUNDS = [">=2.1", ">2.1", ">=1!2.1", ">2.1rc1"]
DECLARED = [
    *("", ">=2", "<2", "<3", "<3.0.0,>=2", "<=3", "<4", "<3.0rc1", "<=3.0rc1"),
    *("~=2.0", "==2.*", "<=2.5", "<2.6", "==2.5.0", "==2.5.*", "~=2.5.1", "~=2.5"),
    *("<3.1", "<2.2", "<1!3", "<1!4", "<3.5"),
]


def allowed(specifiers: str) -> set[Version]:
    limits = SpecifierSet(specifiers)
    return {v for v in VERSIONS if limits.contains(v, prereleases=True)}


def above(bound: str) -> set[Version]:
    """The versions above all that a bound allows.

    A local label is a variant of the version it is put on.
    """
    return {v for v in VERSIONS if v > max(allowed(bound.replace("+cpu", "")))}


def test_the_range_beyond_a_bound_is_all_that_lies_above_what_it_allows():
    for bound in BOUNDS:
        beyond = _beyond(Specifier(bound))
        assert beyond is not None and allowed(beyond) == above(bound), bound
    for bound in LOWER_BOUNDS:
        assert _beyond(Specifier(bound)) is None, bound


def test_the_range_from_the_next_release_starts_past_everything_in_this_one():
    for epoch, release in product((0, 1), [(1,), (2,), (2, 1), (2, 5), (3, 0), (2, 9)]):
        prefix = f"{epoch}!{'.'.join(map(str, release))}.*"
        assert allowed(_from_next(epoch, release)) == {
            v
            for v in VERSIONS
            if v > Version(prefix.removesuffix(".*"))
            and v not in allowed(f"=={prefix}")
        }, prefix


def test_every_upper_bound_of_an_entry_has_a_range_beyond_it():
    for chosen in sequences([*BOUNDS, *LOWER_BOUNDS], 2):
        beyond = ranges_beyond(SpecifierSet(",".join(chosen)), [Version("0")])
        # The bounds of an entry are a set, in no order.
        assert {frozenset(allowed(str(b))) for b in beyond} == {
            frozenset(above(bound)) for bound in chosen if bound in BOUNDS
        }, chosen


def test_an_excluded_version_is_beyond_while_a_lower_one_is_resolved():
    known = [v for v in VERSIONS if v.local is None]
    for version in ["2.5", "2.5.0", "2.6rc1", "3.0", "2.*", "2.5.*", "1!3.*"]:
        prefix = Version(version.removesuffix(".*"))
        # More of a series that is excluded is above each version of it.
        series = allowed(f"=={version}") if version.endswith(".*") else set()
        lower = {v for v in known if v < prefix} | series
        excluded = [SpecifierSet(f"=={version}")]
        alone, limited = SpecifierSet(f"!={version}"), SpecifierSet(f"!={version},<4")
        for resolved in ([], *([v] for v in known), known[:2], known[-2:], known):
            beyond = ranges_beyond(alone, resolved)
            assert beyond == (excluded if lower & set(resolved) else [])
            # It adds to what the other limits of an entry rule out.
            both = ranges_beyond(limited, resolved)
            assert set(both) == {*beyond, SpecifierSet(">=4.dev0")}


def test_an_exclusion_counts_while_a_version_below_it_is_resolved():
    # Locals and post-releases of what is excluded, and releases that no
    # published series gets to, which stand for the end of an excluded one.
    known = [
        *VERSIONS,
        *map(Version, ["0", "2.5+1", "2.5+abc", "2.5+cpu", "2.5+cpu.1", "2.5+zzz"]),
        *map(Version, ["2.5.post1", "2.5.post1.dev0", "2.5.post2", "2.6rc1+cpu"]),
        *map(Version, ["2.99999", "2.5.99999", "2.5.0.99999", "1!3.99999"]),
    ]
    for version in [
        *("2.5", "2.5.0", "v2.5", "2.5+cpu", "2.5+CPU", "2.5.post1", "2.5-1"),
        *("2.6rc1", "2.6.0-RC.1", "2.6.dev0", "3.0", "1!3.0", "0"),
        *("2.*", "2.5.*", "2.5.0.*", "0!2.5.*", "1!3.*"),
    ]:
        spec = Specifier(f"!={version}")
        satisfying = {v for v in known if spec.contains(v, prereleases=True)}
        excluded = set(known) - satisfying
        assert excluded, version
        # An entry is judged for what it rules out once all that is resolved
        # satisfies it.
        near = sorted(satisfying)[::20]
        for resolved in ([], *([v] for v in satisfying), *product(near, repeat=2)):
            before = list(resolved)
            found = _excluded_above(spec, resolved)
            assert list(resolved) == before
            if any(v < max(excluded) for v in resolved):
                assert found is not None, (version, resolved)
                told = SpecifierSet(found)
                assert {
                    v for v in known if told.contains(v, prereleases=True)
                } == excluded, (version, resolved)
            else:
                assert found is None, (version, resolved)


def test_a_range_is_reachable_unless_all_declared_ranges_stay_out_of_it():
    beyond = [">=3.dev0", ">=3.0rc1", ">2.5.0", ">=2.6.dev0", ">=1!3.dev0"]
    reach = {declared: allowed(declared) for declared in [*DECLARED, *beyond]}
    for declared in sequences(DECLARED, 2):
        left = still_reachable(
            [SpecifierSet(d) for d in declared], [SpecifierSet(b) for b in beyond]
        )
        assert left == [
            SpecifierSet(b)
            for b in beyond
            if not declared or any(reach[b] & reach[d] for d in declared)
        ], declared


def test_only_those_whose_ranges_are_not_in_the_lock_are_left_to_be_read():
    bounds = [SpecifierSet(">=3.dev0"), SpecifierSet(">=4.dev0")]
    # Each row is a consumer and the bounds that its ranges leave reachable.
    # uv.lock has the ranges of local packages only, and a package that puts
    # no range on the target leaves everything reachable.
    rows = [
        (Consumer("local", (SpecifierSet("<3"),), None), []),
        (Consumer("wider", (SpecifierSet("<4"),), None), bounds[:1]),
        (Consumer("split", (SpecifierSet("<3"), SpecifierSet("<4")), None), bounds[:1]),
        (Consumer("free", (SpecifierSet(),), None), bounds),
        (Consumer("none", (), None), bounds),
        (Consumer("served", None, "https://x/1.metadata"), bounds),
        (Consumer("source", None, None), bounds),
    ]
    for beyond, chosen in product((bounds, bounds[1:], []), sequences(rows, 3)):
        left, unread = settle_locally(beyond, [consumer for consumer, _ in chosen])
        # Every range holds at once, so each may rule out more.
        assert left == [b for b in beyond if all(b in kept for _, kept in chosen)]
        # Nothing is to be downloaded once nothing is left to be ruled out.
        assert [c.name for c in unread] == [
            c.name for c, _ in chosen if left and c.name in ("served", "source")
        ]


# Each row is a requirement, the range it puts on foo-bar if it is about
# foo-bar, and whether that holds behind a marker only.
REQUIREMENTS = [
    ("other<1", None, False),
    ("foo-bar-baz<1; python_version < '3.9'", None, True),
    ("Foo_Bar <3,>=2", "<3,>=2", False),
    ("foo-bar>=2.5", ">=2.5", False),
    ("foo.bar", "", False),
    ("foo-bar<3; extra == 'x'", "<3", True),
    ("foo-bar<2.2; python_version < '3.9'", "<2.2", True),
    ("FOO-BAR[y]<4; python_version >= '3.9'", "<4", True),
]


def ranges_told(rows) -> list[set[Version]]:
    """What the ranges to be found for foo-bar allow, for rows as above."""
    everywhere = [r for _, r, marked in rows if r is not None and not marked]
    if everywhere:
        # They hold together, so only what all of them allow is left.
        return [set.intersection(*map(allowed, everywhere))]
    return [allowed(r) for _, r, _ in rows if r is not None]


def test_metadata_ranges_cover_every_environment():
    header = "Metadata-Version: 2.1\nName: parent\nVersion: 1.0\n"
    for rows in sequences(REQUIREMENTS, 3):
        text = header + "".join(f"Requires-Dist: {line}\n" for line, _, _ in rows)
        found = ranges_in_metadata(text.encode(), "foo-bar")
        assert found is not None
        assert [allowed(str(r)) for r in found] == ranges_told(rows), text


def test_requirements_of_other_packages_put_no_range_on_the_target():
    for rows in sequences(REQUIREMENTS, 3):
        found = _ranges_in_requirements([line for line, _, _ in rows], "foo-bar")
        assert found is not None
        assert [allowed(str(r)) for r in found] == ranges_told(rows), rows


# Lines that are no valid requirement, each with whether it may be about
# foo-bar. A name ends in a letter or a digit, and any case or run of `-_.`
# in it is the same.
MALFORMED = [
    ("foo-bar (>dev)", True),
    ("Foo_Bar(>=1.0.*)", True),
    ("foo.bar >= 1.0 <2", True),
    ("FOO--bar-(<3)", True),
    ("foo-bar (<3); no_such_marker == '1'", True),
    (">=1.0", True),
    ("", True),
    ("foo (>dev)", False),
    ("foo-bar-baz (>dev)", False),
    ("other >= 1.0 <2", False),
]


def test_a_malformed_line_leaves_the_ranges_unknown_only_if_about_the_target():
    for (bad, about_target), rows, at in product(
        MALFORMED, sequences(REQUIREMENTS, 2), range(3)
    ):
        lines = [line for line, _, _ in rows]
        lines.insert(at, bad)
        text = "Name: parent\n" + "".join(f"Requires-Dist: {x}\n" for x in lines)
        for found in (
            _ranges_in_requirements(lines, "foo-bar"),
            ranges_in_metadata(text.encode(), "foo-bar"),
        ):
            if about_target:
                assert found is None, lines
            else:
                assert found is not None, lines
                assert [allowed(str(r)) for r in found] == ranges_told(rows), lines


def test_only_an_undecodable_requirement_leaves_the_ranges_unknown():
    # Metadata is to be UTF-8, so a byte that is not makes its field unreadable.
    encoded, invalid = "é".encode(), b"\xe9"
    for author, extra, body in product((encoded, invalid), repeat=3):
        text = (
            b"Name: parent\nAuthor: " + author + b"\nRequires-Dist: foo-bar<3\n"
            b"Requires-Dist: other; extra == '" + extra + b"'\n\n" + body + b"\n"
        )
        found = ranges_in_metadata(text, "foo-bar")
        assert found == (None if extra == invalid else (SpecifierSet("<3"),)), text


def test_an_answer_that_is_no_metadata_leaves_the_ranges_unknown():
    # What an index, or a proxy before it, may answer with in place of the file.
    page = b"<!DOCTYPE html>\n<html><head><title>Sign in</title></head></html>\n"
    notice = b"Sign in: https://login.example\n"
    for answer in (b"", b"\n", page, notice, b'{"error": "sign in"}'):
        assert ranges_in_metadata(answer, "foo-bar") is None, answer


def test_ranges_behind_markers_count_only_when_no_other_is_given():
    for rows in sequences(
        list(product(["", "<3", ">=2,<3", ">=2.5"], [False, True])), 3
    ):
        found = _ranges_in_force((SpecifierSet(r), marked) for r, marked in rows)
        expected = ranges_told([("", r, marked) for r, marked in rows])
        assert [allowed(str(r)) for r in found] == expected, rows


def registry(name, *dependencies, **extra):
    return {
        "name": name,
        "version": "1.0",
        "source": {"registry": "https://pypi.org/simple"},
        "dependencies": list(dependencies),
        "wheels": [{"url": f"https://example.com/{name}.whl"}],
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
SPECIFIERS = ["", "<3", ">=2,<3"]


def consumers(*packages, **lock):
    document = {"package": [*packages, registry("foo")], **lock}
    before = deepcopy(document)
    found = find_consumers(document, "Foo")
    assert document == before
    return found


def test_consumers_are_those_reached_without_a_marker():
    assert find_consumers({}, "foo") == []
    # Every way to depend, or not, between the project, two packages and foo,
    # with cycles.
    pairs = [
        (source, target)
        for source in ("demo", "a", "b")
        for target in ("a", "b", "foo")
        if source != target
    ]
    for kinds in product(["absent", "marked", "plain"], repeat=len(pairs)):
        edges = dict(zip(pairs, kinds, strict=True))
        dependencies = {
            source: [
                {"name": target} | (WIN if kind == "marked" else {})
                for (start, target), kind in edges.items()
                if start == source and kind != "absent"
            ]
            for source in ("demo", "a", "b")
        }
        plain = {pair for pair, kind in edges.items() if kind == "plain"}
        paths = {
            "demo": [set()],
            "a": [{("demo", "a")}, {("demo", "b"), ("b", "a")}],
            "b": [{("demo", "b")}, {("demo", "a"), ("a", "b")}],
        }
        found = consumers(
            project(*dependencies["demo"], requires=[FOO]),
            registry("a", *dependencies["a"]),
            registry("b", *dependencies["b"]),
        )
        assert [c.name for c in found] == [
            name
            for name in ("demo", "a", "b")
            if any(path | {(name, "foo")} <= plain for path in paths[name])
        ], edges


def test_consumers_follow_the_extras_and_versions_an_edge_names():
    places = ["nowhere", "dependencies", "x", "y"]
    for old, new, version, extras in product(
        places, places, [None, "1.0", "2.0"], [None, [], ["x"], ["y"], ["x", "y"]]
    ):
        packages = [
            registry(
                "a",
                *([FOO] if place == "dependencies" else []),
                version=number,
                wheels=[{"url": f"https://example.com/a-{number}.whl"}],
                **{
                    "optional-dependencies": {
                        extra: [FOO] if place == extra else [] for extra in ("x", "y")
                    }
                },
            )
            for number, place in (("1.0", old), ("2.0", new))
        ]
        edge: dict[str, object] = {"name": "a"}
        if version is not None:
            edge["version"] = version
        if extras is not None:
            edge["extra"] = extras
        assert consumers(project(edge), *packages) == [
            Consumer("a", None, f"https://example.com/a-{number}.whl.metadata")
            for number, place in (("1.0", old), ("2.0", new))
            if version in (None, number) and place in ("dependencies", *(extras or ()))
        ], (old, new, version, extras)


def test_ranges_of_local_packages_come_from_the_lock():
    # Where the lock says a package is, and whether that is the project itself.
    sources = [
        ({"virtual": "."}, True),
        ({"editable": "."}, True),
        ({"editable": "../demo"}, False),
        ({"directory": "demo"}, False),
    ]
    for (source, own), members, specifier in product(
        sources, [[], ["demo"], ["Demo", "other"], ["other"]], SPECIFIERS
    ):
        line = FOO | ({"specifier": specifier} if specifier else {})
        ranges = (SpecifierSet(specifier),)
        package = project(FOO, requires=[A | {"specifier": "<1"}, line], source=source)
        counted = own or "demo" in [m.lower() for m in members]
        assert consumers(package, manifest={"members": members}) == (
            [Consumer("demo", ranges, None)] if counted else []
        ), (source, members)
        # A path dependency records its ranges like the project does.
        local = registry("a", FOO, source=source, metadata={"requires-dist": [line]})
        assert consumers(project(A), local) == [Consumer("a", ranges, None)]


def test_project_extras_and_groups_count_unless_they_conflict():
    for specifier, conflicting, marked in product(
        SPECIFIERS, [False, True], [False, True]
    ):
        line = FOO | {"specifier": specifier}
        edge = FOO | (WIN if marked else {})
        extra = project(
            requires=[line | {"marker": "extra == 'x'"}],
            **{"optional-dependencies": {"x": [edge]}},
        )
        group = project(
            **{
                "dev-dependencies": {"dev": [edge]},
                "metadata": {"requires-dev": {"dev": [line]}},
            }
        )
        lock = {"conflicts": [[]]} if conflicting else {}
        counted = not conflicting and not marked
        ranges = (SpecifierSet(specifier),)
        for package in (extra, group):
            assert consumers(package, **lock) == (
                [Consumer("demo", ranges, None)] if counted else []
            )
        groups = {"dependency-groups": {"dev": [line | edge]}}
        assert consumers(manifest=groups, **lock) == (
            [Consumer("(dependency-groups)", ranges, None)] if counted else []
        )


def test_another_override_of_the_target_replaces_declared_ranges():
    # Each row is an override and whether it sets foo.
    overrides = [
        (FOO, True),
        ({"name": "FOO", "specifier": ">=1"}, True),
        ({"package": A, "dependencies": [B, FOO]}, True),
        (B, False),
        ({"package": A, "dependencies": [B]}, False),
        ({"package": FOO, "dependencies": [B]}, False),
        ({"package": A}, False),
    ]
    for chosen in sequences(overrides, 3):
        manifest = {"overrides": [override for override, _ in chosen]}
        expected = [] if any(sets for _, sets in chosen) else [served("a")]
        packages = [project(A), registry("a", FOO)]
        assert consumers(*packages, manifest=manifest) == expected, chosen


def test_metadata_is_next_to_the_first_wheel_served_over_https():
    # Each row is a wheel and where its metadata is served, if it is.
    wheels = [
        ({"url": "https://x/1.whl"}, "https://x/1.whl.metadata"),
        ({"url": "https://x/2.whl"}, "https://x/2.whl.metadata"),
        ({"url": "http://x/a.whl"}, None),
        ({"path": "a.whl"}, None),
    ]
    for chosen in sequences(wheels, 3):
        found = [url for _, url in chosen if url is not None]
        package = registry("a", FOO, wheels=[wheel for wheel, _ in chosen])
        assert consumers(project(A), package) == [
            Consumer("a", None, found[0] if found else None)
        ], chosen


def test_metadata_given_for_a_package_stands_in_for_what_it_declares():
    # Each row is an entry of dependency-metadata and the ranges it gives for
    # a 1.0, or None when it is about something else.
    given = [
        ({"name": "A", "version": "1.0", "requires-dist": ["foo<3", "b"]}, ["<3"]),
        ({"name": "a", "requires-dist": ["Foo>=2"]}, [">=2"]),
        ({"name": "a"}, []),
        ({"name": "a", "version": "2.0", "requires-dist": ["foo<3"]}, None),
        ({"name": "b", "version": "1.0", "requires-dist": ["foo<3"]}, None),
    ]
    for length in range(3):
        for chosen in permutations(given, length):
            stated = [ranges for _, ranges in chosen if ranges is not None]
            expected = served("a")
            if stated:
                expected = Consumer("a", tuple(map(SpecifierSet, stated[0])), None)
            manifest = {"dependency-metadata": [entry for entry, _ in chosen]}
            packages = [project(A), registry("a", FOO)]
            assert consumers(*packages, manifest=manifest) == [expected], chosen


def test_a_consumer_tells_the_ranges_it_declares_or_where_they_are_served():
    line, other = FOO | {"specifier": "<3"}, B | {"specifier": "<1"}
    grouped = FOO | {"specifier": ">=2"}
    local = {
        "requires-dist": [other, line],
        "requires-dev": {"dev": [grouped], "lint": [other]},
    }
    given = {"name": "a", "requires-dist": ["foo<4", "b<1"]}
    for metadata, override, with_groups in product(
        (None, {}, local), (None, given, given | {"version": "2.0"}), (False, True)
    ):
        package = registry("A") | (
            {"metadata": metadata} if metadata is not None else {}
        )
        manifest = {"dependency-metadata": [override]} if override else {}
        # What the project gives in the package's place comes first.
        if override == given:
            expected = Consumer("A", (SpecifierSet("<4"),), None)
        elif metadata is None:
            expected = served("A")
        elif not metadata:
            expected = Consumer("A", (), None)
        else:
            declared = SpecifierSet("<3,>=2" if with_groups else "<3")
            expected = Consumer("A", (declared,), None)
        found = _consumer(package, manifest, "foo", with_groups=with_groups)
        assert found == expected, (metadata, override, with_groups)


def test_an_override_sets_the_target_by_its_name_or_for_a_package():
    names = [
        ("foo-bar", True),
        ("Foo_Bar", True),
        ("foo", False),
        ("foo-bar-baz", False),
    ]
    for name, sets in names:
        assert _mentions({"name": name}, "foo-bar") == sets
        # The package an override is scoped to is not what it sets.
        assert not _mentions({"package": {"name": name}}, "foo-bar")
    for chosen in sequences(names, 2):
        scoped = {
            "package": {"name": "foo-bar"},
            "dependencies": [{"name": name} for name, _ in chosen],
        }
        assert _mentions(scoped, "foo-bar") == any(sets for _, sets in chosen)


def test_the_project_is_what_is_locked_from_its_own_directory():
    for kind, place in product(
        ("virtual", "editable", "directory", "registry"), (".", "..", "../demo", "")
    ):
        own = kind in ("virtual", "editable") and place == "."
        assert _is_project({"name": "demo", "source": {kind: place}}) == own
    assert not _is_project({"name": "demo"})


def test_names_are_the_same_in_every_spelling():
    for name, first, second in product(("Foo", "FOO", "foo"), "-_.", ("-", "_", "--")):
        assert _name({"name": f"{name}{first}bar{second}x"}) == "foo-bar-x"
