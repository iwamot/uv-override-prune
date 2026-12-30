"""Verdicts by locks and metadata, some written out here and some from PyPI."""

from pathlib import Path

import pytest
import tomlkit
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.version import Version

from uv_override_prune.analyze_logic import Result
from uv_override_prune.bounds_logic import Consumer
from uv_override_prune.judge_logic import (
    Open,
    _settled,
    judge_requirement,
    judge_scope,
    judge_upper_bound,
    next_url,
    not_evaluated,
    read_resolution,
    with_metadata,
)
from uv_override_prune.lock_logic import Table
from uv_override_prune.scope_logic import Scope

# Locked with the real `uv lock` for a project that depends on requests 2.34.2.
# It declares urllib3<3 and certifi without an upper bound.
FIXTURES = Path(__file__).parent / "fixtures" / "requests"
LOCKED = tomlkit.parse((FIXTURES / "uv.lock").read_text())
# With a later urllib3 than the project gets without its entries.
INSTALLED = tomlkit.parse(
    (FIXTURES / "uv.lock").read_text().replace('version = "2.8.1"', 'version = "2.9.0"')
)
METADATA = (FIXTURES / "requests-2.34.2.metadata").read_bytes()
REQUESTS = Consumer(
    "requests",
    None,
    "https://files.pythonhosted.org/packages/a0/f4/"
    "c67b0b3f1b9245e8d266f0f112c500d50e5b4e83cb6f3b71b6528104182a/"
    "requests-2.34.2-py3-none-any.whl.metadata",
)
LOWERED = Result("prune", "2.9.0 -> 2.8.1 (downgrade)")
URLLIB3 = Open(
    LOWERED, "urllib3", (Version("2.8.1"),), (SpecifierSet(">=3.dev0"),), (REQUESTS,)
)

V2 = Version("2.0")
PRUNE = Result("prune", "2.0")
KEEP = Result("keep", "2.0 (may go past the upper bound later)")
PAST_3, PAST_4 = SpecifierSet(">=3.dev0"), SpecifierSet(">=4.dev0")
A, B = Consumer("a", None, "https://x/a"), Consumer("b", None, "https://x/b")
SOURCE = Consumer("source", None, None)


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (
            OSError(28, "No space left on device"),
            Result("error", "(temporary copy failed: No space left on device)"),
        ),
        (OSError("broken"), Result("error", "(temporary copy failed: broken)")),
        (
            ValueError("Unexpected end of file at line 1 col 0"),
            Result(
                "error",
                "(temporary copy failed: Unexpected end of file at line 1 col 0)",
            ),
        ),
    ],
)
def test_not_evaluated(error: Exception, expected: Result):
    assert not_evaluated(error) == expected


@pytest.mark.parametrize(
    ("lock_text", "expected"),
    [
        (
            'version = 1\n[[package]]\nname = "a"\n',
            {"version": 1, "package": [{"name": "a"}]},
        ),
        ("", {}),
        (None, Result("error", "lock failed")),
        (
            "a = { b = 1, b = 2 }",
            Result("error", '(temporary copy failed: Key "b" already exists.)'),
        ),
    ],
)
def test_read_resolution(lock_text: str | None, expected: Table | Result):
    assert read_resolution(lock_text) == expected


@pytest.mark.parametrize(
    ("req", "lock_doc", "installed", "expected"),
    [
        # Without an upper bound, the versions decide.
        (Requirement("urllib3>=2.1"), LOCKED, INSTALLED, LOWERED),
        (Requirement("urllib3>=2.1"), LOCKED, LOCKED, Result("prune", "2.8.1")),
        (Requirement("urllib3>=2.8.2"), LOCKED, INSTALLED, Result("keep", "2.8.1")),
        (Requirement("urllib3<2"), LOCKED, INSTALLED, Result("keep", "2.8.1")),
        (Requirement("not-locked<2"), LOCKED, INSTALLED, Result("prune", "(unused)")),
        (
            Requirement("requests[socks]<3"),
            LOCKED,
            LOCKED,
            Result("keep", "2.34.2 (adds the extra socks)"),
        ),
        # What it rules out may still be reached, as far as uv.lock tells.
        (Requirement("URLLIB3~=2.1"), LOCKED, INSTALLED, URLLIB3),
        (
            Requirement("urllib3!=3.0"),
            LOCKED,
            LOCKED,
            Open(
                Result("prune", "2.8.1"),
                "urllib3",
                (Version("2.8.1"),),
                (SpecifierSet("==3.0"),),
                (REQUESTS,),
            ),
        ),
        # Lower than what is resolved, an excluded version is past.
        (Requirement("urllib3!=2.0"), LOCKED, LOCKED, Result("prune", "2.8.1")),
        # The project's own range settles these.
        (Requirement("requests<3"), LOCKED, LOCKED, Result("prune", "2.34.2")),
        (
            Requirement("foo<3"),
            {
                "package": [
                    {
                        "name": "demo",
                        "source": {"virtual": "."},
                        "dependencies": [{"name": "foo"}],
                        "metadata": {"requires-dist": [{"name": "foo"}]},
                    },
                    {"name": "foo", "version": "2.0"},
                ]
            },
            {},
            KEEP,
        ),
        # The project itself, with a version that only a build tells.
        (
            Requirement("demo<3"),
            {"package": [{"name": "demo", "version": "0.0.0"}]},
            {"package": [{"name": "demo"}]},
            Result("skip", "(dynamic-metadata)"),
        ),
    ],
)
def test_judge_requirement(
    req: Requirement, lock_doc: Table, installed: Table, expected: Result | Open
):
    assert judge_requirement(req, lock_doc, installed) == expected


@pytest.mark.parametrize(
    ("scope", "expected"),
    [
        (
            Scope(
                "Requests",
                Version("2.34.2"),
                (
                    Requirement("urllib3~=2.1"),
                    Requirement("idna>=3"),
                    Requirement("charset-normalizer>=99"),
                    # requests does not depend on it, so the entry adds it.
                    Requirement("extra-one>=1"),
                ),
            ),
            [
                ("urllib3", URLLIB3),
                ("idna", Result("prune", "3.22")),
                ("charset-normalizer", Result("keep", "3.5.3")),
                ("extra-one", Result("keep", "(added to Requests)")),
            ],
        ),
        (Scope("requests", None, ()), []),
        (
            Scope("flask", None, (Requirement("idna>=3"),)),
            Result("prune", "(unused)"),
        ),
        (
            Scope("requests", Version("1"), (Requirement("idna>=3"),)),
            Result("prune", "(unused)"),
        ),
    ],
)
def test_judge_scope(scope: Scope, expected: Result | list[tuple[str, Result | Open]]):
    assert judge_scope(scope, LOCKED, INSTALLED) == expected


@pytest.mark.parametrize(
    ("judged", "expected"),
    [
        (Open(PRUNE, "foo", (V2,), (PAST_3,), (A, B)), "https://x/a"),
        # A package without a wheel on the index.
        (Open(PRUNE, "foo", (V2,), (PAST_3,), (SOURCE, B)), None),
        (Open(PRUNE, "foo", (V2,), (PAST_3,), ()), None),
    ],
)
def test_next_url(judged: Open, expected: str | None):
    assert next_url(judged) == expected


@pytest.mark.parametrize(
    ("judged", "answer", "expected"),
    [
        # The real metadata, which has urllib3<3.
        (URLLIB3, METADATA, LOWERED),
        # One package with a low enough range settles it, whatever is unread.
        (
            Open(PRUNE, "foo", (V2,), (PAST_3, PAST_4), (A, B)),
            b"Name: a\nRequires-Dist: foo<3\n",
            PRUNE,
        ),
        (
            Open(PRUNE, "foo", (V2,), (PAST_3,), (B,), failed=("a",)),
            b"Name: b\nRequires-Dist: foo~=2.0\n",
            PRUNE,
        ),
        # A higher one leaves what is below it to the next package.
        (
            Open(PRUNE, "foo", (V2,), (PAST_3, PAST_4), (A, B)),
            b"Name: a\nRequires-Dist: foo<4\n",
            Open(PRUNE, "foo", (V2,), (PAST_3,), (B,)),
        ),
        (
            Open(PRUNE, "foo", (V2,), (PAST_3, PAST_4), (A,)),
            b"Name: a\nRequires-Dist: foo<4\n",
            KEEP,
        ),
        (
            Open(PRUNE, "foo", (V2,), (PAST_3,), (A,)),
            b"Name: a\nRequires-Dist: foo\n",
            KEEP,
        ),
        # Metadata that is not served, is none, or cannot be read.
        (
            Open(PRUNE, "foo", (V2,), (PAST_3,), (SOURCE, B)),
            None,
            Open(PRUNE, "foo", (V2,), (PAST_3,), (B,), unavailable=("source",)),
        ),
        (
            Open(PRUNE, "foo", (V2,), (PAST_3,), (B,), unavailable=("a",)),
            b"<!DOCTYPE html>\n<html></html>\n",
            Result("skip", "(no metadata: a, b)"),
        ),
        (
            Open(PRUNE, "foo", (V2,), (PAST_3,), (A,)),
            b"Name: a\nRequires-Dist: foo (>dev)\n",
            Result("skip", "(no metadata: a)"),
        ),
        # A download that failed.
        (
            Open(PRUNE, "foo", (V2,), (PAST_3,), (A, B)),
            TimeoutError("timed out"),
            Open(PRUNE, "foo", (V2,), (PAST_3,), (B,), failed=("a",)),
        ),
        (
            Open(PRUNE, "foo", (V2,), (PAST_3,), (B,), ("a",), ("source",)),
            ValueError("no URL"),
            Result("error", "(metadata fetch failed: a, b)"),
        ),
        # With nothing to be read, an answer changes nothing.
        (
            Open(PRUNE, "foo", (V2,), (PAST_3,), ()),
            b"Name: a\nRequires-Dist: foo<3\n",
            KEEP,
        ),
    ],
)
def test_with_metadata(
    judged: Open, answer: bytes | Exception | None, expected: Result | Open
):
    assert with_metadata(judged, answer) == expected


@pytest.mark.parametrize(
    ("judged", "expected"),
    [
        # It waits only while something unread could change it.
        (
            Open(PRUNE, "foo", (V2,), (PAST_3,), (A,)),
            Open(PRUNE, "foo", (V2,), (PAST_3,), (A,)),
        ),
        (Open(PRUNE, "foo", (V2,), (), (A,)), PRUNE),
        (Open(PRUNE, "foo", (V2,), (), (), ("a",), ("b",)), PRUNE),
        (Open(PRUNE, "foo", (V2,), (PAST_3,), ()), KEEP),
        (
            Open(PRUNE, "foo", (V2,), (PAST_3,), (), ("a",)),
            Result("error", "(metadata fetch failed: a)"),
        ),
    ],
)
def test_settled(judged: Open, expected: Result | Open):
    assert _settled(judged) == expected


@pytest.mark.parametrize(
    ("resolved", "beyond", "failed", "unavailable", "expected"),
    [
        ([V2], [], [], [], None),
        ([V2], [], ["a"], ["b"], None),
        ([V2], [PAST_3], [], [], KEEP),
        (
            [V2, Version("1.10"), Version("1.9")],
            [PAST_3, SpecifierSet("==2.5")],
            [],
            [],
            Result("keep", "1.9, 1.10, 2.0 (may go past the upper bound later)"),
        ),
        # What `!=` excludes is no upper bound.
        (
            [V2],
            [SpecifierSet("==2.5"), SpecifierSet("==3.*")],
            [],
            [],
            Result("keep", "2.0 (may reach an excluded version later)"),
        ),
        # A failure outranks what is not available.
        (
            [V2],
            [PAST_3],
            ["a", "b"],
            ["c"],
            Result("error", "(metadata fetch failed: a, b)"),
        ),
        ([V2], [PAST_3], [], ["c", "d"], Result("skip", "(no metadata: c, d)")),
    ],
)
def test_judge_upper_bound(
    resolved: list[Version],
    beyond: list[SpecifierSet],
    failed: list[str],
    unavailable: list[str],
    expected: Result | None,
):
    assert judge_upper_bound(resolved, beyond, failed, unavailable) == expected
