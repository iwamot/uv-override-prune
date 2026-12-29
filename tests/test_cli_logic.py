from itertools import product

from enumeration import sequences

from uv_override_prune.analyze_logic import Result
from uv_override_prune.audit_logic import AuditReport, EntryResult
from uv_override_prune.cli_logic import closing_lines, counted, entry_line

STATUSES = ["prune", "keep", "skip", "error"]
ENTRIES = ["a", "foo>=1.0", "foo>=1.0", '{ package = "日本", version = "1" }']


def test_only_one_entry_is_counted_in_the_singular():
    told = [counted(["foo"] * n) for n in (0, 1, 2, 11)]
    assert told == ["0 entries", "1 entry", "2 entries", "11 entries"]


def test_the_lines_of_a_section_have_their_parts_in_the_same_columns():
    for items in sequences(ENTRIES, 3):
        for status, value in product(STATUSES, ["2.0", "(has-marker)"]):
            for item in items:
                line = entry_line(item, Result(status, value), items)
                label, rest = line[:8], line[8:]
                assert label.strip() == f"[{status.upper()}]"
                assert rest.startswith(item)
                assert rest.endswith(f"  {value}")
                assert rest.split() == [*item.split(), value]
                # The longest entry has two spaces after it.
                longest = max(items, key=len)
                assert len(rest) == len(f"{longest}  {value}")


def test_the_end_tells_what_was_pruned_or_can_be_and_what_was_not_evaluated():
    for statuses, fixed in product(sequences(STATUSES, 3), (False, True)):
        report = AuditReport(
            tuple(
                EntryResult("override-dependencies", "foo>=1.0", Result(status, "x"))
                for status in statuses
            )
        )
        first, *others = closing_lines(report, fixed=fixed, path="demo/a.toml")
        pruned = {
            0: "No prunable entries found.",
            1: "Pruned 1 entry from demo/a.toml.",
            2: "Pruned 2 entries from demo/a.toml.",
            3: "Pruned 3 entries from demo/a.toml.",
        }[statuses.count("prune")]
        if "prune" in statuses and not fixed:
            assert first == "Run with --fix to prune entries marked [PRUNE]."
        else:
            assert first == pruned
        assert (
            others
            == {
                0: [],
                1: ["1 entry could not be evaluated."],
                2: ["2 entries could not be evaluated."],
                3: ["3 entries could not be evaluated."],
            }[statuses.count("error")]
        )
