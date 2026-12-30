"""The lines that the command prints, without printing them."""

from collections.abc import Sequence
from pathlib import Path

from .analyze_logic import Result
from .audit_logic import AuditReport, AuditTargets

_LABELS = {
    "prune": "[PRUNE]",
    "keep": "[KEEP] ",
    "skip": "[SKIP] ",
    "error": "[ERROR]",
}


def shown_path(given: Path | None) -> str:
    """The path of the pyproject.toml to audit, as the user knows it."""
    return "./pyproject.toml" if given is None else str(given)


def missing_file_line(shown: str) -> str:
    """The line that tells that there is no file at a path."""
    return f"File not found: {shown}"


def unreadable_line(error: Exception) -> str:
    """The line that tells why a project could not be read."""
    if isinstance(error, OSError | UnicodeDecodeError):
        return f"error: cannot read pyproject.toml or uv.lock: {error}"
    return f"error: malformed pyproject.toml: {error}"


def is_missing_uv(targets: AuditTargets, uv: str | None) -> bool:
    """Whether there are entries to evaluate and no uv to do it, given where
    it was found."""
    return targets.has_entries and uv is None


MISSING_UV_LINE = "error: uv not found on PATH"


def unpruned_line(shown: str, error: Exception) -> str:
    """The line that tells why the entries of a file could not be removed."""
    return f"error: cannot prune {shown}: {error}"


def failure_line(error: Exception) -> str:
    """The line that tells why a run came to an end before its result."""
    return f"error: {error}"


def opening_notes(targets: AuditTargets) -> list[str]:
    """What is to be known of an audit before its verdicts."""
    if targets.has_entries and targets.lock_text is None:
        return ["note: uv.lock not found; evaluating against a fresh resolution"]
    return []


def counted(entries: Sequence[object]) -> str:
    """How many entries there are, in words."""
    return f"{len(entries)} {'entry' if len(entries) == 1 else 'entries'}"


def section_line(section: str, items: Sequence[str]) -> str:
    """The line above the entries of a section."""
    return f"=== {section} ({counted(items)}) ==="


def entry_line(entry: str, result: Result, items: Sequence[str]) -> str:
    """The line of an entry, its value in one column with those of `items`."""
    width = max((len(item) for item in items), default=0)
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
