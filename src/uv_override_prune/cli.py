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

from tomlkit.exceptions import ParseError

from . import __version__
from .audit_logic import AuditReport, EntryResult
from .audit_service import apply_fix, evaluate_section, load_targets
from .cli_logic import closing_lines, counted, entry_line


def main() -> int:
    # Each evaluation takes seconds, so per-entry progress must reach the
    # terminal as soon as it is printed even when stdout is piped.
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(line_buffering=True)
    if isinstance(sys.stderr, io.TextIOWrapper):
        sys.stderr.reconfigure(line_buffering=True)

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
    args = parser.parse_args()

    display_path = "./pyproject.toml" if args.pyproject is None else str(args.pyproject)
    pyproject_path = Path(display_path)

    try:
        if not pyproject_path.exists():
            print(f"File not found: {display_path}", file=sys.stderr)
            return 2

        try:
            targets = load_targets(pyproject_path)
        except ParseError as e:
            print(f"error: malformed pyproject.toml: {e}", file=sys.stderr)
            return 2
        except (OSError, UnicodeDecodeError) as e:
            print(f"error: cannot read pyproject.toml or uv.lock: {e}", file=sys.stderr)
            return 2
        if targets.has_entries and shutil.which("uv") is None:
            print("error: uv not found on PATH", file=sys.stderr)
            return 2
        if targets.has_entries and targets.lock_text is None:
            print(
                "note: uv.lock not found; evaluating against a fresh resolution",
                file=sys.stderr,
            )

        entries: list[EntryResult] = []
        for section, items in targets.sections:
            print(f"=== {section} ({counted(items)}) ===")
            for entry in evaluate_section(targets, section, items):
                entries.append(entry)
                print(entry_line(entry.entry, entry.result, items))
            print()

        report = AuditReport(entries=tuple(entries))
        fixing = args.fix and bool(report.prunable())
        if fixing:
            try:
                apply_fix(pyproject_path, report.by_section())
            except OSError as e:
                print(f"error: cannot prune {display_path}: {e}", file=sys.stderr)
                return 2
        for line in closing_lines(report, fixed=fixing, path=display_path):
            print(line)
        return report.exit_code(fixed=fixing)
    except OSError as e:
        print(f"error: {e}", file=sys.stderr)
        # Python ends with another code when what stdout could not take fails
        # once more at the end.
        with contextlib.suppress(OSError):
            sys.stdout.close()
        return 2


if __name__ == "__main__":
    sys.exit(main())
