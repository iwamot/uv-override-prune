from collections.abc import Mapping
from pathlib import Path

import pytest
import tomlkit
from tomlkit import TOMLDocument
from tomlkit.items import Item

from uv_override_prune.rewrite_logic import (
    _absolute,
    _from_copy,
    _get_table,
    _index_locations,
    _is_same_entry,
    _paths,
    _patterns,
    _shown,
    _texts,
    _without_entry,
    dynamic_build_fields,
    entry_text,
    find_uv_array,
    pin_dynamic_version,
    prepare_modified_text,
    remove_entries,
    rewrite_paths,
)

OVERRIDES, CONSTRAINTS = "override-dependencies", "constraint-dependencies"
DEMO = Path("/demo")

SCOPED = '{ package = { name = "httpx" }, dependencies = ["anyio>=4.0"] }'

# Python shows no number of this many digits.
HUGE = "0x" + "f" * 5000

# Text without a path, a dynamic field or an entry, in ways of TOML that a
# change to another part must leave as they are.
UNTOUCHED = """\
# Settings.
[project]
name = 'demo'   # note
description = "say \\"hi\\" \\\\ 日本語"
version = "1.0"
dynamic = [ "readme" ]

[tool.other]
path = "a"
members = ["a"]
"""


@pytest.mark.parametrize(
    ("doc", "expected"),
    [
        (
            tomlkit.parse(
                "[tool.uv]\nconstraint-dependencies = ['a']\n"
                "override-dependencies = ['foo>=1.0', 'a b']\n"
            ),
            ["foo>=1.0", "a b"],
        ),
        (tomlkit.parse("tool = { uv = { override-dependencies = [] } }"), []),
        # Tables may also be listed one by one.
        (
            tomlkit.parse(
                "[[tool.uv.override-dependencies]]\npackage = { name = 'x' }\n"
                "[[tool.uv.override-dependencies]]\npackage = { name = 'y' }\n"
            ),
            [{"package": {"name": "x"}}, {"package": {"name": "y"}}],
        ),
        (tomlkit.parse("[tool.uv]\nconstraint-dependencies = ['a']\n"), None),
        (tomlkit.parse(""), None),
        (tomlkit.parse("tool = 3"), None),
        (tomlkit.parse("[tool]\nuv = []"), None),
    ],
)
def test_find_uv_array(doc: TOMLDocument, expected: list[object] | None):
    assert find_uv_array(doc, OVERRIDES) == expected


@pytest.mark.parametrize(
    "doc",
    [
        tomlkit.parse("[tool.uv]\noverride-dependencies = 3\n"),
        tomlkit.parse("[tool.uv]\noverride-dependencies = 'foo>=1.0'\n"),
        tomlkit.parse("[tool.uv]\noverride-dependencies = { a = 1 }\n"),
        tomlkit.parse("[tool.uv]\noverride-dependencies = true\n"),
    ],
)
def test_find_uv_array_refuses(doc: TOMLDocument):
    assert (
        repr(find_uv_array(doc, OVERRIDES))
        == "ValueError('[tool.uv] override-dependencies is not a list')"
    )


@pytest.mark.parametrize(
    ("item", "expected"),
    [
        (tomlkit.value('"idna>=3.0"'), "idna>=3.0"),
        (
            tomlkit.value("'click>=8.0; python_version >= \"3.10\"'"),
            'click>=8.0; python_version >= "3.10"',
        ),
        (tomlkit.value('"""bar>=1,\r\n<2"""'), "bar>=1,\n<2"),
        # A table is shown as it is written.
        (tomlkit.value(SCOPED), SCOPED),
        (
            tomlkit.value("{package={name='x'},dependencies=[\r\n'a']}"),
            "{package={name='x'},dependencies=[\n'a']}",
        ),
        (tomlkit.value("3"), "3"),
        pytest.param(tomlkit.value(HUGE), HUGE, id="huge"),
    ],
)
def test_entry_text(item: Item, expected: str):
    assert entry_text(item) == expected


@pytest.mark.parametrize(
    ("item", "expected"),
    [
        (tomlkit.value("'a'"), "a"),
        (tomlkit.value("0x10"), "16"),
        pytest.param(tomlkit.value(HUGE), HUGE, id="huge"),
    ],
)
def test_shown(item: Item, expected: str):
    assert _shown(item) == expected


@pytest.mark.parametrize(
    ("text", "original_dir", "expected"),
    [
        (UNTOUCHED, DEMO, UNTOUCHED),
        ("", DEMO, ""),
        (
            "[project]\nreadme = 'docs/README.md' # note\n",
            DEMO,
            "[project]\nreadme = '/demo/docs/README.md' # note\n",
        ),
        (
            "[project]\nreadme = { file = 'a.md', content-type = 'text/plain' }\n",
            DEMO,
            (
                "[project]\n"
                "readme = { file = '/demo/a.md', content-type = 'text/plain' }\n"
            ),
        ),
        (
            "[project]\nreadme = { text = 'a.md' }\n",
            DEMO,
            "[project]\nreadme = { text = 'a.md' }\n",
        ),
        (
            (
                "[tool.uv.sources]\n"
                "a = { path = '../a', editable = true }\n"
                "b = { path = '/abs/../b' }\n"
                "c = { git = 'https://example.com/c.git', subdirectory = 'c' }\n"
                "d = [{ path = './d', marker = 'x' }, { index = 'i' }]\n"
            ),
            DEMO,
            (
                "[tool.uv.sources]\n"
                "a = { path = '/demo/../a', editable = true }\n"
                "b = { path = '/abs/../b' }\n"
                "c = { git = 'https://example.com/c.git', subdirectory = 'c' }\n"
                "d = [{ path = '/demo/d', marker = 'x' }, { index = 'i' }]\n"
            ),
        ),
        (
            (
                "[tool.uv.workspace]\nmembers = ['packages/*', '/abs/x']\n"
                "exclude = ['packages/[ab]']\n"
            ),
            DEMO,
            (
                '[tool.uv.workspace]\nmembers = ["/demo/packages/*", "/abs/x"]\n'
                'exclude = ["/demo/packages/[ab]"]\n'
            ),
        ),
        # The copy is the project itself, not the one it was copied from.
        (
            "[tool.uv.workspace]\nmembers = ['.', 'libs/*']\n",
            Path("/a[b]c"),
            '[tool.uv.workspace]\nmembers = [".", "/a[[]b]c/libs/*"]\n',
        ),
        (
            (
                "[tool.uv.sources]\na = { path = '.' }\n"
                "b = { workspace = '../b' }\nc = { workspace = true }\n"
            ),
            DEMO,
            (
                "[tool.uv.sources]\na = { path = '.' }\n"
                "b = { workspace = '/demo/../b' }\nc = { workspace = true }\n"
            ),
        ),
        # What a glob would read in the name of the directory is escaped, and
        # a path that is no pattern has it as it is.
        (
            (
                "[tool.uv.workspace]\nmembers = ['p/*']\n"
                "[tool.uv.sources]\na = { path = 'a' }\n"
            ),
            Path("/a[b]c/st*r/wh?t"),
            (
                '[tool.uv.workspace]\nmembers = ["/a[[]b]c/st[*]r/wh[?]t/p/*"]\n'
                "[tool.uv.sources]\na = { path = '/a[b]c/st*r/wh?t/a' }\n"
            ),
        ),
        # The location of an index is a URL or a path.
        (
            (
                "[tool.uv]\nindex-url = 'https://example.com/simple'\n"
                "extra-index-url = ['file:///w', 'a/b:c']\n"
                "find-links = ['wheels', '/wheels', 'ftp://a/b']\n"
                "[[tool.uv.index]]\nname = 'i'\nurl = '../日本語'\n"
            ),
            DEMO,
            (
                "[tool.uv]\nindex-url = 'https://example.com/simple'\n"
                "extra-index-url = ['file:///w', \"/demo/a/b:c\"]\n"
                'find-links = ["/demo/wheels", "/wheels", \'ftp://a/b\']\n'
                "[[tool.uv.index]]\nname = 'i'\nurl = '/demo/../日本語'\n"
            ),
        ),
        # uv is left to refuse values of another kind.
        (
            "[tool.uv]\nsources = 3\nworkspace = []\nindex = { url = 'a' }\n",
            DEMO,
            "[tool.uv]\nsources = 3\nworkspace = []\nindex = { url = 'a' }\n",
        ),
        (
            "[project]\nreadme = 3\n[tool.uv.sources]\na = 1\nb = { path = 42 }\n",
            DEMO,
            "[project]\nreadme = 3\n[tool.uv.sources]\na = 1\nb = { path = 42 }\n",
        ),
        ("project = 1\ntool = 'a'\n", DEMO, "project = 1\ntool = 'a'\n"),
    ],
)
def test_rewrite_paths(text: str, original_dir: Path, expected: str):
    assert rewrite_paths(text, original_dir) == expected


@pytest.mark.parametrize("text", ["[tool.uv\n", "a = { b = 1, b = 2 }\n"])
def test_rewrite_paths_refuses(text: str):
    assert isinstance(rewrite_paths(text, DEMO), ValueError)


@pytest.mark.parametrize(
    ("doc", "expected"),
    [
        (tomlkit.parse("project.readme = 'a'"), [({"readme": "a"}, "readme")]),
        (
            tomlkit.parse("project.readme = { file = 'a', text = 'b' }"),
            [({"file": "a", "text": "b"}, "file")],
        ),
        (
            tomlkit.parse(
                "[tool.uv.sources]\na = { path = '1' }\nb = { git = '2' }\n"
                "c = [{ path = '3' }, { index = '4' }, { path = '5' }]\nd = '6'\n"
                "e = { workspace = '7' }\nf = { workspace = true }\n"
            ),
            [
                ({"path": "1"}, "path"),
                ({"path": "3"}, "path"),
                ({"path": "5"}, "path"),
                ({"workspace": "7"}, "workspace"),
            ],
        ),
        (
            tomlkit.parse("tool.uv.workspace.members = ['a']\ntool.x.path = 'b'"),
            [],
        ),
        (tomlkit.parse(""), []),
    ],
)
def test_paths(doc: TOMLDocument, expected: list[tuple[object, object]]):
    assert _paths(doc) == expected


@pytest.mark.parametrize(
    ("doc", "expected"),
    [
        (
            tomlkit.parse(
                "[tool.uv.workspace]\nexclude = ['c']\nmembers = ['a', 'b']\n"
            ),
            [(["a", "b"], 0), (["a", "b"], 1), (["c"], 0)],
        ),
        (tomlkit.parse("tool.uv.sources.a.path = 'a'\ntool.x.members = ['b']"), []),
        (tomlkit.parse(""), []),
    ],
)
def test_patterns(doc: TOMLDocument, expected: list[tuple[object, object]]):
    assert _patterns(doc) == expected


@pytest.mark.parametrize(
    ("doc", "expected"),
    [
        (
            tomlkit.parse(
                "[tool.uv]\nindex = [{ url = '1', name = 'x' }, { name = 'y' }]\n"
                "index-url = '2'\nextra-index-url = ['3']\nfind-links = ['4', '5']\n"
                "cache-dir = '6'\n"
            ),
            [
                ({"url": "1", "name": "x"}, "url"),
                (
                    {
                        "index": [{"url": "1", "name": "x"}, {"name": "y"}],
                        "index-url": "2",
                        "extra-index-url": ["3"],
                        "find-links": ["4", "5"],
                        "cache-dir": "6",
                    },
                    "index-url",
                ),
                (["3"], 0),
                (["4", "5"], 0),
                (["4", "5"], 1),
            ],
        ),
        (tomlkit.parse("[[tool.uv.index]]\nurl = '1'\n"), [({"url": "1"}, "url")]),
        (tomlkit.parse("tool.uv.index = 'a'"), []),
        (tomlkit.parse(""), []),
    ],
)
def test_index_locations(doc: TOMLDocument, expected: list[tuple[object, object]]):
    assert _index_locations(doc) == expected


@pytest.mark.parametrize(
    ("held", "expected"),
    [
        ({"key": "a", "other": "b"}, [({"key": "a", "other": "b"}, "key")]),
        ({"key": ""}, [({"key": ""}, "key")]),
        ({"key": ["a", 1, "b"]}, [(["a", 1, "b"], 0), (["a", 1, "b"], 2)]),
        ({"key": []}, []),
        ({"key": 1}, []),
        ({"key": {"key": "a"}}, []),
        ({"other": "a"}, []),
        # What is no table has nothing under a key.
        ("key", []),
        (["key"], []),
        (None, []),
    ],
)
def test_texts(held: object, expected: list[tuple[object, object]]):
    assert _texts(held, "key") == expected


@pytest.mark.parametrize(
    ("doc", "expected"),
    [
        # uv has to build the project to learn these three.
        (
            tomlkit.parse(
                "project.dynamic = ['requires-python', 'version', 'dependencies', "
                "'optional-dependencies']"
            ),
            ["dependencies", "optional-dependencies", "requires-python"],
        ),
        (tomlkit.parse("project.dynamic = ['dependencies']"), ["dependencies"]),
        (
            tomlkit.parse("project.dynamic = ['version', 'readme', 'classifiers', 3]"),
            [],
        ),
        (tomlkit.parse("project.dynamic = 'dependencies'"), []),
        (tomlkit.parse("project.dependencies = []"), []),
        (tomlkit.parse("project = 3"), []),
        (tomlkit.parse(""), []),
    ],
)
def test_dynamic_build_fields(doc: TOMLDocument, expected: list[str]):
    assert dynamic_build_fields(doc) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (UNTOUCHED, UNTOUCHED),
        ("", ""),
        (
            "[project]\nname = 'demo'\ndynamic = ['version']\n[tool.x]\na = 1\n",
            "[project]\nname = 'demo'\nversion = \"0.0.0\"\n[tool.x]\na = 1\n",
        ),
        (
            "[project]\ndynamic = ['readme', 'version', 'license']\n",
            "[project]\ndynamic = ['readme', 'license']\nversion = \"0.0.0\"\n",
        ),
        # uv takes a field that is listed twice.
        (
            "[project]\ndynamic = ['version', 'readme', 'version']\n",
            "[project]\ndynamic = ['readme']\nversion = \"0.0.0\"\n",
        ),
        (
            "[project]\nversion = '1.0'\ndynamic = ['readme']\n",
            "[project]\nversion = '1.0'\ndynamic = ['readme']\n",
        ),
        ("project.dynamic = 'version'\n", "project.dynamic = 'version'\n"),
        ("project = 3\n", "project = 3\n"),
        ("dynamic = ['version']\n", "dynamic = ['version']\n"),
    ],
)
def test_pin_dynamic_version(text: str, expected: str):
    assert pin_dynamic_version(text) == expected


@pytest.mark.parametrize("text", ["[tool.uv\n", "a = { b = 1, b = 2 }\n"])
def test_pin_dynamic_version_refuses(text: str):
    assert isinstance(pin_dynamic_version(text), ValueError)


@pytest.mark.parametrize(
    ("parent", "keys", "expected"),
    [
        ({"a": {"b": {"c": 1}}}, (), {"a": {"b": {"c": 1}}}),
        ({"a": {"b": {"c": 1}}}, ("a",), {"b": {"c": 1}}),
        ({"a": {"b": {"c": 1}}}, ("a", "b"), {"c": 1}),
        ({"a": {"b": {"c": 1}}}, ("a", "b", "c"), None),
        ({"a": {"b": {"c": 1}}}, ("b",), None),
        ({"a": ["b"]}, ("a", "b"), None),
        ({"a": "b"}, ("a", "b"), None),
        ({"a": {}}, ("a",), {}),
    ],
)
def test_get_table(
    parent: dict[str, object],
    keys: tuple[str, ...],
    expected: Mapping[str, object] | None,
):
    assert _get_table(parent, *keys) == expected


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("a/b c", "/demo/a/b c"),
        ("./a", "/demo/a"),
        # Whatever is there, a link included, is what the path led to.
        ("a/../b", "/demo/a/../b"),
        ("../a", "/demo/../a"),
        ("", "/demo"),
        ("/abs/../a", "/abs/../a"),
    ],
)
def test_absolute(path: str, expected: str):
    assert _absolute(path, DEMO) == expected


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        (".", "."),
        ("./", "."),
        ("../demo", "."),
        ("/demo/", "."),
        ("a/..", "."),
        ("a", "/demo/a"),
        ("..", "/demo/.."),
        ("../demo2", "/demo/../demo2"),
        ("/abs", "/abs"),
    ],
)
def test_from_copy(path: str, expected: str):
    assert _from_copy(path, DEMO) == expected


@pytest.mark.parametrize(
    ("text", "by_section", "expected"),
    [
        (UNTOUCHED, {}, UNTOUCHED),
        # Comments on other lines stay, and one copy goes for each time that
        # an entry is given.
        (
            (
                "# Settings.\n[tool.uv]\noverride-dependencies = [\n"
                '    "foo>=1.0", # first\n    "bar", # kept\n'
                '    "foo>=1.0", # second\n]\n'
                "constraint-dependencies = ['foo>=1.0']\n"
            ),
            {OVERRIDES: ["foo>=1.0"]},
            (
                "# Settings.\n[tool.uv]\noverride-dependencies = [\n"
                '    "bar", # kept\n    "foo>=1.0", # second\n]\n'
                "constraint-dependencies = ['foo>=1.0']\n"
            ),
        ),
        (
            (
                "[tool.uv]\noverride-dependencies = ['a', 'b', 'a']\n"
                "constraint-dependencies = ['a']\n"
            ),
            {OVERRIDES: ["a", "a"], CONSTRAINTS: ["a"]},
            "[tool.uv]\noverride-dependencies = ['b']\nconstraint-dependencies = []\n",
        ),
        # An entry goes as it was spelled, and no other spelling of it.
        (
            "[tool.uv]\noverride-dependencies = ['Foo >= 1', 'foo>=1']\n",
            {OVERRIDES: ["foo>=1"]},
            "[tool.uv]\noverride-dependencies = ['Foo >= 1']\n",
        ),
        # A BOM and the line endings stay, also in an entry that spans lines.
        (
            (
                "\ufeff[tool.uv]\r\noverride-dependencies = [\r\n"
                '  """bar>=1,\r\n<2""", # note\r\n'
                "  { package = { name = 'a' },\r\n  dependencies = [] }, # note\r\n"
                "  'foo', # note\r\n]\r\nx = 1\r\n"
            ),
            {
                OVERRIDES: [
                    "bar>=1,\n<2",
                    "{ package = { name = 'a' },\n  dependencies = [] }",
                ]
            },
            (
                "\ufeff[tool.uv]\r\noverride-dependencies = [\r\n"
                "  'foo', # note\r\n]\r\nx = 1\r\n"
            ),
        ),
    ],
)
def test_remove_entries(text: str, by_section: dict[str, list[str]], expected: str):
    assert remove_entries(text, by_section) == expected


@pytest.mark.parametrize(
    ("text", "by_section", "expected"),
    [
        ("a = { b = 1, b = 2 }\n", {}, ValueError('Key "b" already exists.')),
        (
            "[tool.uv]\noverride-dependencies = 3\n",
            {OVERRIDES: ["foo"]},
            ValueError("[tool.uv] override-dependencies is not a list"),
        ),
        (
            "[tool.uv]\noverride-dependencies = ['foo']\n",
            {OVERRIDES: ["bar"]},
            ValueError("no entry bar in override-dependencies"),
        ),
        (
            "[tool.uv]\noverride-dependencies = ['foo']\n",
            {OVERRIDES: ["foo", "foo"]},
            ValueError("no entry foo in override-dependencies"),
        ),
        # Another section has it.
        (
            "[tool.uv]\noverride-dependencies = ['foo']\n",
            {CONSTRAINTS: ["foo"]},
            ValueError("no entry foo in constraint-dependencies"),
        ),
    ],
)
def test_remove_entries_refuses(
    text: str, by_section: dict[str, list[str]], expected: ValueError
):
    assert repr(remove_entries(text, by_section)) == repr(expected)


@pytest.mark.parametrize(
    ("text", "entry", "expected"),
    [
        # Spellings that PEP 440, PEP 503 and PEP 508 give one meaning.
        ("Foo.Bar >= 8", "foo-bar>=8.0", True),
        ("FOO__bar(>=v8.0.0)", "foo-bar>=8.0", True),
        ("foo-bar <9,>=8", "foo-bar>=8.0,<9.0", True),
        ("foo==8.0.0-RC.1", "foo==8c1", True),
        ("foo==8.0-1", "foo==8.0.post1", True),
        ("foo==8+CPU-1", "foo==8.0+cpu.1", True),
        ("foo [Z_S, a]>=8", "foo[a,z-s]>=8", True),
        ("foo>=8;python_version>='3.9'", 'foo>=8; python_version >= "3.9"', True),
        ("Foo@https://x/a.whl", "foo @ https://x/a.whl", True),
        # Requirements that differ.
        ("foobar>=8.0", "foo-bar>=8.0", False),
        ("foo>8.0", "foo>=8.0", False),
        ("foo>=8.0.1", "foo>=8.0", False),
        ("foo>=1!8.0", "foo>=8.0", False),
        ("foo==8.0", "foo==8.0rc1", False),
        ("foo==8.0", "foo==8.0+cpu", False),
        ("foo[a]>=8", "foo>=8", False),
        ("foo>=8; python_version >= '3.9'", "foo>=8", False),
        ("foo", "foo>=8", False),
        # How many parts the version has matters to these two operators.
        ("foo~=8.0.0", "foo~=8.0", False),
        ("foo==8.0.*", "foo==8.*", False),
        # What is no requirement is the same as itself only.
        ("a b", "a b", True),
        ("a  b", "a b", False),
        ("a b", "foo>=8", False),
        ("foo>=8", "a b", False),
        # A scoped override is the same only when every character is.
        (SCOPED, SCOPED, True),
        ("{package={name='httpx'},dependencies=['anyio>=4.0']}", SCOPED, False),
        ("{ x = 'cafe\u0301' }", "{ x = 'caf\u00e9' }", False),
        ("anyio>=4.0", SCOPED, False),
        (SCOPED, "anyio>=4.0", False),
    ],
)
def test_is_same_entry(text: str, entry: str, expected: bool):
    assert _is_same_entry(text, entry) == expected


@pytest.mark.parametrize(
    ("text", "section_key", "entry", "expected"),
    [
        # Every copy goes, in any spelling, and from that section alone.
        (
            (
                "[tool.uv]\noverride-dependencies = [\n  'click>=8.0', # one\n"
                "  'foo', # kept\n  'Click >= 8.0.0', # two\n  'click>=8.1', # kept\n]\n"
                "constraint-dependencies = ['click>=8.0']\n"
            ),
            OVERRIDES,
            "click>=8.0",
            (
                "[tool.uv]\noverride-dependencies = [\n"
                "  'foo', # kept\n  'click>=8.1', # kept\n]\n"
                "constraint-dependencies = ['click>=8.0']\n"
            ),
        ),
        (
            f"[tool.uv]\noverride-dependencies = ['anyio>=4.0', {SCOPED}]\n",
            OVERRIDES,
            SCOPED,
            "[tool.uv]\noverride-dependencies = ['anyio>=4.0']\n",
        ),
        (
            "[tool.uv]\noverride-dependencies = ['foo']\n",
            CONSTRAINTS,
            "foo",
            "[tool.uv]\noverride-dependencies = ['foo']\n",
        ),
        (UNTOUCHED, OVERRIDES, "foo", UNTOUCHED),
    ],
)
def test_without_entry(text: str, section_key: str, entry: str, expected: str):
    assert _without_entry(text, section_key, entry) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("a = { b = 1, b = 2 }\n", ValueError('Key "b" already exists.')),
        (
            "[tool.uv]\noverride-dependencies = 3\n",
            ValueError("[tool.uv] override-dependencies is not a list"),
        ),
    ],
)
def test_without_entry_refuses(text: str, expected: ValueError):
    assert repr(_without_entry(text, OVERRIDES, "foo")) == repr(expected)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # The copy is locked in a directory that holds nothing else.
        (
            (
                "[project]\nname = 'demo'\ndynamic = ['version']\nreadme = 'README.md'\n"
                "[tool.uv]\noverride-dependencies = ['foo>=1.0', 'bar']\n"
            ),
            (
                "[project]\nname = 'demo'\nreadme = '/demo/README.md'\n"
                'version = "0.0.0"\n'
                "[tool.uv]\noverride-dependencies = ['bar']\n"
            ),
        ),
        (UNTOUCHED, UNTOUCHED),
    ],
)
def test_prepare_modified_text(text: str, expected: str):
    assert prepare_modified_text(text, OVERRIDES, "foo>=1.0", DEMO) == expected


@pytest.mark.parametrize(
    "text",
    [
        "[tool.uv\n",
        "<<<<<<< HEAD\n",
        "[tool.uv]\noverride-dependencies = 'foo>=1.0'\n",
    ],
)
def test_prepare_modified_text_refuses(text: str):
    assert isinstance(
        prepare_modified_text(text, OVERRIDES, "foo>=1.0", DEMO), ValueError
    )
