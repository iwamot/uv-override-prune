import pytest
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.version import Version

from uv_override_prune.parse_logic import (
    _is_ordered,
    read_requirement,
    read_specifiers,
    read_toml,
    read_version,
)

# Python turns 4300 digits into a number, but not the number after that one
# back into text.
LONG = "9" * 4300
LONGEST = "9" * 4299


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", {}),
        ("a = 1\n'b c' = \"日本語\"\n", {"a": 1, "b c": "日本語"}),
        ("a = [1, 'x', []]\r\nb = {}\r\n", {"a": [1, "x", []], "b": {}}),
        ("[a.b]\nc = true\n[a]\nd = 1\n", {"a": {"b": {"c": True}, "d": 1}}),
        ("[[a]]\nb = 1\n[[a]]\n", {"a": [{"b": 1}, {}]}),
    ],
)
def test_read_toml(text: str, expected: dict[str, object]):
    assert read_toml(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        # Texts that end too early.
        "[a",
        "a",
        "a = ",
        "a = [",
        "a = '",
        # Keys that are given twice, in each place that has keys.
        "a = 1\na = 2",
        "[a]\n[a]",
        "a.b = 1\n[a]",
        "a = { b = 1, b = 2 }",
        # What an editor or a merge may leave.
        "\ufeffa = 1",
        "<<<<<<< HEAD\n",
        "\x00",
        "a = 2020-13-45",
        f"a = {LONG}0",
        "a = " + "[" * 5000,
        ".".join(["a"] * 5000) + " = 1",
    ],
)
def test_read_toml_refuses(text: str):
    assert isinstance(read_toml(text), ValueError)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("a = 1\na = 2", 'Key "a" already exists. at line 2 col 0'),
        ("a = { b = 1, b = 2 }", 'Key "b" already exists.'),
    ],
)
def test_read_toml_tells_why(text: str, expected: str):
    assert str(read_toml(text)) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1", Version("1")),
        ("v1.0", Version("1.0")),
        ("1!2.0-RC.1", Version("1!2.0rc1")),
        ("1.0-1", Version("1.0.post1")),
        ("1.0.dev0", Version("1.0.dev0")),
        ("1.0+cpu", Version("1.0+cpu")),
        (" 1.0 ", Version("1.0")),
        (LONGEST, Version(LONGEST)),
        (LONG, None),
        ("", None),
        (" ", None),
        ("one", None),
        ("1.*", None),
        ("1..0", None),
        ("日本語", None),
        ("\ud800", None),
        # What a table may hold in place of a text.
        (None, None),
        (1, None),
        (1.0, None),
        (["1.0"], None),
        ({}, None),
    ],
)
def test_read_version(text: object, expected: Version | None):
    assert read_version(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", SpecifierSet()),
        (">=1.0", SpecifierSet(">=1.0")),
        (">1.0,<=2,!=1.5", SpecifierSet("!=1.5,<=2,>1.0")),
        (" ~= 1.0 , < 2 ", SpecifierSet("~=1.0,<2")),
        ("==1.*", SpecifierSet("==1.*")),
        ("!=1.*", SpecifierSet("!=1.*")),
        ("==1.0+cpu", SpecifierSet("==1.0+cpu")),
        # `===` compares text, which need not be a version.
        ("===one", SpecifierSet("===one")),
        (">=", None),
        ("1.0", None),
        ("=>1", None),
        (">=one", None),
        # Forms that PEP 440 does not allow with the operator.
        ("~=1", None),
        (">=1.*", None),
        ("<1.0+cpu", None),
        (">=1.0,>=one", None),
        (f"<{LONG}", None),
        (f"==1.{LONG}.*", None),
        (f">=1.0,!={LONG}", None),
    ],
)
def test_read_specifiers(text: str, expected: SpecifierSet | None):
    assert read_specifiers(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("foo", Requirement("foo")),
        ("foo >= 1.0", Requirement("foo>=1.0")),
        ("Foo.Bar[a,b] (<2)", Requirement("foo-bar[b,a]<2")),
        ("foo>=1;python_version>'3'", Requirement("foo>=1; python_version > '3'")),
        ("foo @ https://x/a.whl", Requirement("foo @ https://x/a.whl")),
        ("foo===one", Requirement("foo===one")),
        ("", None),
        (" ", None),
        (">=1", None),
        ("foo bar", None),
        ("foo[a", None),
        ("foo>=", None),
        ("foo (>dev)", None),
        ("foo; no_marker == '1'", None),
        ("日本語>=1", None),
        ("\ud800", None),
        ("{}", None),
        (f"foo<{LONG}", None),
    ],
)
def test_read_requirement(text: str, expected: Requirement | None):
    assert read_requirement(text) == expected


@pytest.mark.parametrize(
    ("specifiers", "expected"),
    [
        (SpecifierSet(), True),
        (SpecifierSet(">=1.0,<2"), True),
        (SpecifierSet("==1.*"), True),
        (SpecifierSet("!=1.*"), True),
        (SpecifierSet("===one"), True),
        (SpecifierSet(f"==={LONG}"), True),
        (SpecifierSet(f"<{LONGEST}"), True),
        (SpecifierSet(f"<{LONG}"), False),
        (SpecifierSet(f"=={LONG}.*"), False),
        (SpecifierSet(f">=1.0,<{LONG}"), False),
    ],
)
def test_is_ordered(specifiers: SpecifierSet, expected: bool):
    assert _is_ordered(specifiers) == expected
