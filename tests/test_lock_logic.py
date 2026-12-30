import pytest

from uv_override_prune.lock_logic import (
    Table,
    _listed,
    read_lock,
    table,
    tables,
    text,
    texts,
)


@pytest.mark.parametrize(
    ("parent", "expected"),
    [
        ({"a": {"x": 1}, "b": {"y": 2}}, {"x": 1}),
        ({"a": {}}, {}),
        # uv leaves out a table that is empty.
        ({}, {}),
        ({"b": {"x": 1}}, {}),
        # What is of another kind reads as if it were not there.
        ({"a": "text"}, {}),
        ({"a": 3}, {}),
        ({"a": None}, {}),
        ({"a": [{"x": 1}]}, {}),
    ],
)
def test_table(parent: Table, expected: Table):
    assert table(parent, "a") == expected


@pytest.mark.parametrize(
    ("parent", "expected"),
    [
        ({"a": [{"x": 1}, {}, {"x": 1}]}, [{"x": 1}, {}, {"x": 1}]),
        ({"a": []}, []),
        ({}, []),
        ({"b": [{"x": 1}]}, []),
        ({"a": ["a", {"x": 1}, 3, None, [{"y": 1}]]}, [{"x": 1}]),
        ({"a": {"x": {"y": 1}}}, []),
        ({"a": "text"}, []),
        ({"a": b"text"}, []),
        ({"a": 3}, []),
        ({"a": None}, []),
    ],
)
def test_tables(parent: Table, expected: list[Table]):
    assert tables(parent, "a") == expected


@pytest.mark.parametrize(
    ("parent", "expected"),
    [
        ({"a": "x", "b": "y"}, "x"),
        ({"a": ""}, ""),
        ({}, ""),
        ({"b": "y"}, ""),
        ({"a": 3}, ""),
        ({"a": None}, ""),
        ({"a": ["x"]}, ""),
        ({"a": {"a": "x"}}, ""),
        # Python cannot show a number of this many digits.
        ({"a": 10**5000}, ""),
    ],
)
def test_text(parent: Table, expected: str):
    assert text(parent, "a") == expected


@pytest.mark.parametrize(
    ("parent", "expected"),
    [
        ({"a": ["x", "", "x"]}, ["x", "", "x"]),
        ({"a": []}, []),
        ({}, []),
        ({"b": ["x"]}, []),
        ({"a": [{"x": 1}, "x", 3, None, ["y"]]}, ["x"]),
        # A text is no list of its letters.
        ({"a": "text"}, []),
        ({"a": {"x": "y"}}, []),
        ({"a": True}, []),
    ],
)
def test_texts(parent: Table, expected: list[str]):
    assert texts(parent, "a") == expected


@pytest.mark.parametrize(
    ("parent", "kind", "expected"),
    [
        ({"a": ["x", {"y": 1}, 3]}, str, ["x"]),
        ({"a": ["x", {"y": 1}, 3]}, dict, [{"y": 1}]),
        ({"a": ("x", "y")}, str, ["x", "y"]),
        ({"a": "text"}, str, []),
        ({"a": {"x": "y"}}, str, []),
        ({}, str, []),
    ],
)
def test_listed(parent: Table, kind: type, expected: list[object]):
    assert _listed(parent, "a", kind) == expected


@pytest.mark.parametrize(
    ("lock_text", "expected"),
    [
        (
            'version = 1\n\n[[package]]\nname = "foo"\n\n[[package]]\nname = "bar"\n',
            {"version": 1, "package": [{"name": "foo"}, {"name": "bar"}]},
        ),
        ("", {}),
        # A project without a uv.lock.
        (None, {}),
        # Files that uv does not take either.
        ("not toml", {}),
        ("[[package]\n", {}),
        ("a = 1\na = 2\n", {}),
    ],
)
def test_read_lock(lock_text: str | None, expected: Table):
    assert read_lock(lock_text) == expected
