"""CLI entry point for uv-override-prune.

A thin wrapper around `load_targets`, `evaluate_section` and `apply_fix` of
`audit_service` that handles argument parsing, streaming output, and
exit codes.
"""

import argparse
import contextlib
import io
import shutil
import sys
from pathlib import Path
from typing import TextIO

from . import __version__
from .audit_logic import INCOMPLETE, AuditReport, AuditTargets, EntryResult
from .audit_service import apply_fix, evaluate_section, load_targets
from .cli_logic import (
    MISSING_UV_LINE,
    closing_lines,
    entry_line,
    failure_line,
    is_missing_uv,
    missing_file_line,
    opening_notes,
    section_line,
    shown_path,
    unpruned_line,
    unreadable_line,
)


def main() -> int:
    _flush_each_line(sys.stdout)
    _flush_each_line(sys.stderr)
    args = _parser().parse_args()
    try:
        return _run(shown_path(args.pyproject), fix=args.fix)
    except (OSError, UnicodeEncodeError) as e:
        print(failure_line(e), file=sys.stderr)
        # Python ends with another code when what stdout could not take fails
        # once more at the end.
        with contextlib.suppress(OSError):
            sys.stdout.close()
        return INCOMPLETE


def _flush_each_line(stream: TextIO) -> None:
    """Have each line reach the terminal as soon as it is printed, also when
    the output is piped: each evaluation takes seconds."""
    if isinstance(stream, io.TextIOWrapper):
        stream.reconfigure(line_buffering=True)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Detect prunable override-dependencies / "
            "constraint-dependencies in uv projects."
        ),
    )
    parser.add_argument(
        "pyproject",
        nargs="?",
        default=None,
        type=Path,
        help="Path to pyproject.toml (default: ./pyproject.toml)",
    )
    parser.add_argument(
        "--fix",
        action="store_true",
        help="Remove prunable entries from pyproject.toml in place",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    return parser


def _run(shown: str, *, fix: bool) -> int:
    """Audit the pyproject.toml at a path, and give the exit code."""
    path = Path(shown)
    targets = _load(path, shown)
    if targets is None:
        return INCOMPLETE
    for line in opening_notes(targets):
        print(line, file=sys.stderr)

    report = _evaluate(targets)
    fixing = report.is_to_fix(asked=fix)
    if fixing and not _prune(path, shown, report):
        return INCOMPLETE
    for line in closing_lines(report, fixed=fixing, path=shown):
        print(line)
    return report.exit_code(fixed=fixing)


def _load(path: Path, shown: str) -> AuditTargets | None:
    """Read what to audit, or print why there can be no audit."""
    if not path.exists():
        print(missing_file_line(shown), file=sys.stderr)
        return None
    try:
        targets = load_targets(path)
    except (OSError, ValueError) as e:
        print(unreadable_line(e), file=sys.stderr)
        return None
    if is_missing_uv(targets, shutil.which("uv")):
        print(MISSING_UV_LINE, file=sys.stderr)
        return None
    return targets


def _evaluate(targets: AuditTargets) -> AuditReport:
    """Evaluate every entry, printing each verdict as it is known."""
    entries: list[EntryResult] = []
    for section, items in targets.sections:
        print(section_line(section, items))
        for entry in evaluate_section(targets, section, items):
            entries.append(entry)
            print(entry_line(entry.entry, entry.result, items))
        print()
    return AuditReport(entries=tuple(entries))


def _prune(path: Path, shown: str, report: AuditReport) -> bool:
    """Remove what is to prune, or print why that failed; whether it is gone."""
    try:
        apply_fix(path, report.by_section())
    except (OSError, ValueError) as e:
        print(unpruned_line(shown, e), file=sys.stderr)
        return False
    return True


if __name__ == "__main__":
    sys.exit(main())
