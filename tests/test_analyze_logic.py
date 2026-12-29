from itertools import pairwise, product

import tomlkit
from enumeration import sequences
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

# Minors 9 and 10 put a release whose text sorts the other way from its
# number next to its neighbours.
RELEASES = list(product([0, 1, 2], [0, 9, 10]))


def test_classification_agrees_with_numeric_bounds():
    cases = [
        (bound, strict, releases)
        for bound, strict in product(RELEASES, [False, True])
        for releases in sequences(RELEASES, 3)
    ] + [
        ((1, 0), False, []),
        ((2, 0), False, [(2, 1), (2, 0), (2, 1)]),
        ((2, 0), True, [(2, 0)]),
        ((2, 0), False, [(2, 1), (1, 9), (1, 8), (1, 9)]),
    ]
    for bound, strict, releases in cases:
        # Plain major.minor releases compare as integer pairs, independently
        # of packaging's specifier implementation. Other PEP 440 forms are
        # outside this domain.
        major, minor = bound
        op = ">" if strict else ">="
        req = Requirement(f"foo{op}{major}.{minor}")
        resolved = [Version(f"{major}.{minor}") for major, minor in releases]
        below = [r for r in releases if r < bound or (strict and r == bound)]
        expected = ", ".join(
            f"{major}.{minor}" for major, minor in sorted(set(below or releases))
        )
        result = classify(req, resolved)
        case = (bound, strict, releases)
        assert result.status == ("keep" if below else "prune"), case
        assert result.value == (expected if releases else "(unused)"), case
        assert classify(req, resolved[::-1]) == result, case
        assert classify(req, resolved + resolved) == result, case


def test_classification_shows_what_pruning_would_lower():
    req = Requirement("foo>=0.9,<3")
    # Releases the entry allows, so that every verdict is to prune.
    allowed = [r for r in RELEASES if r >= (0, 9)]

    def versions(releases):
        return [Version(f"{major}.{minor}") for major, minor in releases]

    def shown(releases):
        return ", ".join(f"{major}.{minor}" for major, minor in sorted(set(releases)))

    for resolved, installed in product(sequences(allowed, 2), repeat=2):
        if not resolved:
            continue
        # One end of what is locked now would be below where it was.
        lowered = installed and any(
            sorted(resolved)[end] < sorted(installed)[end] for end in (0, -1)
        )
        value = shown(resolved)
        if lowered:
            value = f"{shown(installed)} -> {value} (downgrade)"
        case = (resolved, installed)
        result = classify(req, versions(resolved), versions(installed))
        assert result == Result("prune", value), case
        # A version below the bound decides alone, whatever is installed.
        kept = classify(req, versions([(0, 8), *resolved]), versions(installed))
        assert kept == Result("keep", "0.8"), case


def test_nothing_is_decided_on_a_version_that_is_not_known():
    known = [None, [], [Version("0.8")], [Version("1.0")], [Version("9")]]
    for resolved, installed, extras in product(known, known, ([], ["x"])):
        result = classify(Requirement("foo[x]>=0.9,<3"), resolved, installed, extras)
        unknown = result == Result("skip", "(dynamic-metadata)")
        assert unknown == (resolved is None or installed is None)


def test_an_entry_is_kept_for_the_extras_that_nothing_else_asks_for():
    req = Requirement("foo[x,y]>=1")
    versions = [Version("0.9"), Version("1.0"), Version("2.0")]
    for resolved, installed, extras in product(
        sequences(versions, 2), sequences(versions, 2), sequences(["x", "y"], 2)
    ):
        alone = classify(req, resolved, installed)
        result = classify(req, resolved, installed, extras)
        # A package that is not locked has no use for its extras.
        if extras and resolved and alone.status == "prune":
            told = f"{alone.value} (adds the extra {', '.join(extras)})"
            assert result == Result("keep", told)
        else:
            assert result == alone


def test_only_entries_that_compare_versions_are_supported():
    limits = [
        ">=1.0",
        ">1.0",
        "<=2.0",
        "<2.0",
        "==1.5",
        "==1.*",
        "~=1.0",
        "!=1.5",
        "!=1.*",
    ]
    others = ["===1.5"]
    for extra, chosen in product(["", "[a]"], sequences(limits + others, 3)):
        req = Requirement(f"foo{extra}{','.join(chosen)}")
        supported = bool(chosen) and not set(chosen) & set(others)
        assert is_supported(req) == supported, chosen
    assert not is_supported(Requirement("foo @ https://example.com/package.whl"))


SPELLINGS = [
    ("foo", "Foo", "FOO"),
    ("flask-login", "Flask_Login", "flask.login"),
    ("ruamel-yaml", "ruamel.yaml", "RUAMEL_YAML"),
]


def test_an_entry_is_locked_unless_something_says_that_would_not_judge_it():
    # The first that holds is the one that is told.
    for specifier, marker, needs_build in product(
        [">=3", "~=3.1", ">=3,<4", "!=3", "===3", ""],
        ["", "; python_version >= '3'"],
        [False, True],
    ):
        reasons = [
            "(unsupported-specifier)" if specifier in ("===3", "") else None,
            "(has-marker)" if marker else None,
            "(dynamic-metadata)" if needs_build else None,
        ]
        told = [Result("skip", reason) for reason in reasons if reason]
        verdict = judge_unlocked(f"idna{specifier}{marker}", needs_build=needs_build)
        assert verdict == (told[0] if told else None)
    for needs_build in (False, True):
        for entry, verdict in {
            "not a requirement": Result("error", "parse error"),
            "": Result("error", "parse error"),
        }.items():
            assert judge_unlocked(entry, needs_build=needs_build) == verdict


def test_lock_lookup_returns_matching_forks_in_their_original_order():
    # A row that does not match keeps the canonical spelling, so only matching
    # rows vary it.
    releases = [(1, 9), (1, 10)]
    rows = [(True, r, s) for r, s in product(releases, [0, 1, 2])]
    rows += [(False, r, 0) for r in releases]
    cases = [
        (spellings, chosen) for spellings in SPELLINGS for chosen in sequences(rows, 3)
    ] + [
        (
            SPELLINGS[0],
            [
                (True, (2, 0), 0),
                (False, (3, 0), 0),
                (True, (1, 5), 1),
                (True, (1, 5), 2),
            ],
        ),
        (SPELLINGS[1], [(True, (0, 6), 0)]),
        (SPELLINGS[2], [(True, (0, 18), 0)]),
    ]
    for spellings, chosen in cases:
        # Matching rows are identified before names are spelled, so the oracle
        # does not share the lookup's package-name normalization.
        packages = [
            {
                "name": spellings[spelling] if matches else "other-" + spellings[0],
                "version": f"{major}.{minor}",
            }
            for matches, (major, minor), spelling in chosen
        ]
        expected = [
            Version(f"{major}.{minor}")
            for matches, (major, minor), _ in chosen
            if matches
        ]
        plain = {"package": packages}
        parsed = tomlkit.parse(tomlkit.dumps(plain))
        for document in (plain, parsed):
            for name in spellings:
                assert find_resolved_versions(document, name) == expected, chosen
            assert find_resolved_versions(document, "missing-" + spellings[0]) == []


def test_a_version_that_the_lock_does_not_record_leaves_the_versions_unknown():
    # uv.lock has no version for a local package that declares it dynamic.
    packages = [
        {"name": "foo", "version": "1.0"},
        {"name": "foo", "version": "2.0"},
        {"name": "foo", "source": {"editable": "packages/foo"}},
        {"name": "bar", "source": {"editable": "packages/bar"}},
        {"name": "bar", "version": "3.0"},
    ]
    for chosen in sequences(packages, 3):
        for name in ("foo", "bar"):
            named = [p for p in chosen if p["name"] == name]
            recorded = [Version(str(p["version"])) for p in named if "version" in p]
            found = find_resolved_versions({"package": chosen}, name)
            if len(recorded) < len(named):
                assert found is None, chosen
            else:
                assert found == recorded, chosen


DUPLICATE_TEMPLATES = [
    ("base", "{name}>={version}.0"),
    ("base", "{alias} >= {version}.0.0"),
    ("higher", "{name}>={version}.1"),
    ("strict", "{name}>{version}.0"),
    ("other", "other-{name}>={version}.0"),
    ("marked", '{name}>={version}.0; python_version >= "3.10"'),
    ("marked", "{alias} >= {version}.0.0; python_version >= '3.10'"),
    ("extras", "{name}[a,b]>={version}.0"),
    ("extras", "{alias}[b,a]>={version}.0.0"),
    (None, "not a valid req"),
]


def test_duplicate_removal_keeps_the_first_of_each_requirement():
    base, other = DUPLICATE_TEMPLATES[0], DUPLICATE_TEMPLATES[4]
    cases = [
        (name, version, entries)
        for name, version in product(["foo", "click", "some-package"], [0, 1, 20])
        for entries in sequences(DUPLICATE_TEMPLATES, 3)
    ] + [
        ("foo", 1, [base, other, base, base]),
        ("click", 8, [("base", "click>=8.0"), ("base", "Click >= 8.0.0")]),
    ]
    for name, version, entries in cases:
        # Identities describe equivalent input spellings. The oracle uses their
        # first positions without parsing requirements or reproducing a seen
        # set.
        identities = [identity for identity, _ in entries]
        expected = frozenset(
            i
            for i, identity in enumerate(identities)
            if identity is not None and i != identities.index(identity)
        )
        original = [
            text.format(
                name=name, alias=name.upper().replace("-", "_"), version=version
            )
            for _, text in entries
        ]
        values = original.copy()
        duplicates = duplicate_indexes(values)
        assert duplicates == expected, original
        assert values == original
        survivors = [value for i, value in enumerate(values) if i not in duplicates]
        assert duplicate_indexes(survivors) == frozenset(), original


def test_the_same_requirement_is_recognised_in_any_spelling():
    for name, version in product(["foo", "click", "some-package"], [0, 1, 20]):
        spelled = [
            (
                identity,
                text.format(
                    name=name, alias=name.upper().replace("-", "_"), version=version
                ),
            )
            for identity, text in DUPLICATE_TEMPLATES
        ]
        for (identity, raw), (other, text) in product(spelled, repeat=2):
            if other is not None:
                assert is_same_requirement(raw, Requirement(text)) == (
                    identity == other
                ), (raw, text)


def test_versions_are_listed_once_each_from_the_lowest():
    for releases in sequences(RELEASES, 3):
        listed = join_versions([Version(f"{a}.{b}") for a, b in releases])
        read = [tuple(map(int, v.split("."))) for v in listed.split(", ") if v]
        assert set(read) == set(releases)
        assert all(low < high for low, high in pairwise(read))


def test_only_a_table_is_a_scoped_override():
    for name, extra, bound in product(
        ("foo", "Some_pkg"), ("", "[a]"), ("", ">=1.0", "; python_version < '3'")
    ):
        entry = f"{name}{extra}{bound}"
        assert not is_scoped(entry)
        for opening, closing in (("{", "}"), ("{ ", " }")):
            table = f'package = {{ name = "{name}" }}, dependencies = ["{entry}"]'
            assert is_scoped(f"{opening}{table}{closing}")
