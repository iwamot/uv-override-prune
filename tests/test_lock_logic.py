from itertools import product

from uv_override_prune.lock_logic import table, tables


def test_a_table_that_is_not_there_reads_as_empty():
    for key, value in product(("a", "b"), ({}, {"x": 1})):
        assert table({"a": value}, key) == (value if key == "a" else {})


def test_a_list_that_is_not_there_reads_as_empty():
    for key, size in product(("a", "b"), range(3)):
        held = [{"x": i} for i in range(size)]
        parent = {"a": held}
        found = tables(parent, key)
        assert found == (held if key == "a" else [])
        # The list is the caller's to extend.
        found.append({})
        assert parent == {"a": [{"x": i} for i in range(size)]}
