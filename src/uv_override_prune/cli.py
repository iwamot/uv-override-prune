"""CLI entry point for uv-override-prune.

A thin wrapper around `load_targets`, `evaluate_section` and `apply_fix` of
`audit_service` that handles argument parsing, streaming output, and
exit codes.
"""

import argparse
import io
import shutil
import sys
from pathlib import Path

from tomlkit.exceptions import ParseError

from . import __version__
from .audit_logic import AuditReport, EntryResult
from .audit_service import apply_fix, evaluate_section, load_targets

_LABELS = {
    "prune": "[PRUNE]",
    "keep": "[KEEP] ",
    "skip": "[SKIP] ",
    "error": "[ERROR]",
}


def main() -> int:
    # Equivalent to running under PYTHONUNBUFFERED=1: each evaluation
    # takes seconds, so per-entry progress must reach the terminal as
    # soon as it is printed even when stdout is piped.
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(write_through=True)
    if isinstance(sys.stderr, io.TextIOWrapper):
        sys.stderr.reconfigure(write_through=True)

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

    if args.pyproject is None:
        pyproject_path = Path("pyproject.toml")
        display_path = "./pyproject.toml"
    else:
        pyproject_path = args.pyproject
        display_path = str(args.pyproject)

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
    has_entries = any(items for _, items in targets.sections)
    if has_entries and shutil.which("uv") is None:
        print("error: uv not found on PATH", file=sys.stderr)
        return 2
    if has_entries and targets.lock_text is None:
        print(
            "note: uv.lock not found; evaluating against a fresh resolution",
            file=sys.stderr,
        )

    all_entries: list[EntryResult] = []
    for section, items in targets.sections:
        n = len(items)
        word = "entry" if n == 1 else "entries"
        print(f"=== {section} ({n} {word}) ===")
        if not items:
            print()
            continue
        entry_w = max(len(e) for e in items)
        results = evaluate_section(targets, section, items)
        for raw, result in zip(items, results, strict=True):
            er = EntryResult(section=section, entry=raw, result=result)
            all_entries.append(er)
            print(f"{_LABELS[er.status]} {raw:<{entry_w}}  {result.value}")
        print()

    report = AuditReport(entries=tuple(all_entries))
    prunable = report.prunable()
    fixed = args.fix and bool(prunable)
    if not prunable:
        print("No prunable entries found.")
    elif fixed:
        try:
            apply_fix(pyproject_path, report.by_section())
        except OSError as e:
            print(f"error: cannot prune {display_path}: {e}", file=sys.stderr)
            return 2
        n = len(prunable)
        word = "entry" if n == 1 else "entries"
        print(f"Pruned {n} {word} from {display_path}.")
    else:
        print("Run with --fix to prune entries marked [PRUNE].")
    errors = report.errors()
    if errors:
        n = len(errors)
        word = "entry" if n == 1 else "entries"
        print(f"{n} {word} could not be evaluated.")
    return report.exit_code(fixed=fixed)


if __name__ == "__main__":
    sys.exit(main())
