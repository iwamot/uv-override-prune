from itertools import product

import tomlkit
from enumeration import sequences
from packaging.requirements import Requirement
from packaging.version import Version

from uv_override_prune.analyze import (
    Result,
    classify,
    duplicate_indexes,
    find_resolved_versions,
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
    req = Requirement("foo>=1.0,<3")
    cases = [
        (["2.0"], [], "2.0"),
        (["2.0"], ["2.0"], "2.0"),
        (["2.10"], ["2.9"], "2.10"),
        (["2.9"], ["2.10"], "2.10 -> 2.9 (downgrade)"),
        (["2.0", "1.0"], ["2.0"], "2.0 -> 1.0, 2.0 (downgrade)"),
        (["1.0"], ["1.0", "2.0"], "1.0, 2.0 -> 1.0 (downgrade)"),
    ]
    for resolved, installed, value in cases:
        result = classify(
            req, [Version(v) for v in resolved], [Version(v) for v in installed]
        )
        assert result == Result("prune", value)
    kept = classify(req, [Version("0.9")], [Version("2.0")])
    assert kept == Result("keep", "0.9")


SPELLINGS = [
    ("foo", "Foo", "FOO"),
    ("flask-login", "Flask_Login", "flask.login"),
    ("ruamel-yaml", "ruamel.yaml", "RUAMEL_YAML"),
]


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


def test_find_resolved_versions_handles_empty_lock():
    assert find_resolved_versions({}, "foo") == []
    assert find_resolved_versions({"package": []}, "foo") == []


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
