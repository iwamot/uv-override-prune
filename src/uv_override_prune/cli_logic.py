"""The lines that the command prints, without printing them."""

from collections.abc import Sequence

from .analyze_logic import Result
from .audit_logic import AuditReport

_LABELS = {
    "prune": "[PRUNE]",
    "keep": "[KEEP] ",
    "skip": "[SKIP] ",
    "error": "[ERROR]",
}


def counted(entries: Sequence[object]) -> str:
    """How many entries there are, in words."""
    return f"{len(entries)} {'entry' if len(entries) == 1 else 'entries'}"


def entry_line(entry: str, result: Result, items: Sequence[str]) -> str:
    """The line of an entry, its value in one column with those of `items`."""
    width = max(len(item) for item in items)
    return f"{_LABELS[result.status]} {entry:<{width}}  {result.value}"


def closing_lines(report: AuditReport, *, fixed: bool, path: str) -> list[str]:
    """What an audit comes to, and what can be done about it.

    `fixed` tells that the prunable entries were removed from `path`.
    """
    prunable = report.prunable()
    if not prunable:
        lines = ["No prunable entries found."]
    elif fixed:
        lines = [f"Pruned {counted(prunable)} from {path}."]
    else:
        lines = ["Run with --fix to prune entries marked [PRUNE]."]
    errors = report.errors()
    if errors:
        lines.append(f"{counted(errors)} could not be evaluated.")
    return lines
