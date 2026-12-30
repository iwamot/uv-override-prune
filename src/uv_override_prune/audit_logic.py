"""What an audit is given and what it reports, without any I/O."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .analyze_logic import Result, Status
from .lock_logic import Table, read_lock
from .parse_logic import read_toml
from .rewrite_logic import dynamic_build_fields, entry_text, find_uv_array

FIELDS = ("override-dependencies", "constraint-dependencies")

# The exit code of an audit that is incomplete.
INCOMPLETE = 2

# In seconds.
LOCK_TIMEOUT = 180


@dataclass(frozen=True)
class EntryResult:
    """The audit outcome for a single override/constraint entry."""

    section: str  # "override-dependencies" | "constraint-dependencies"
    entry: str
    result: Result

    @property
    def status(self) -> Status:
        return self.result.status


@dataclass(frozen=True)
class AuditReport:
    """The audit outcome for a whole pyproject.toml.

    Immutable: `entries` is a tuple, and the dataclass is frozen so the
    field cannot be reassigned post-construction.
    """

    entries: tuple[EntryResult, ...]

    def prunable(self) -> list[EntryResult]:
        """Entries that are safe to remove (status == 'prune')."""
        return [e for e in self.entries if e.status == "prune"]

    def errors(self) -> list[EntryResult]:
        """Entries that could not be evaluated (status == 'error')."""
        return [e for e in self.entries if e.status == "error"]

    def is_to_fix(self, *, asked: bool) -> bool:
        """Whether pyproject.toml is to be changed: when asked, for something."""
        return asked and bool(self.prunable())

    def exit_code(self, *, fixed: bool) -> int:
        """Process exit code for this report.

        An entry that could not be evaluated means the audit is incomplete,
        which outranks everything else: a clean-looking run that skipped its
        checks must not pass CI.
        """
        if self.errors():
            return INCOMPLETE
        if self.prunable() and not fixed:
            return 1
        return 0

    def by_section(self) -> dict[str, list[str]]:
        """Prunable entries grouped by field name (input shape for apply_fix)."""
        out: dict[str, list[str]] = {}
        for e in self.prunable():
            out.setdefault(e.section, []).append(e.entry)
        return out


@dataclass(frozen=True)
class AuditTargets:
    """The parsed pyproject.toml input for an audit run.

    Holds the original TOML text, its directory (for resolving relative
    paths in the modified copy), the project's `uv.lock` text (None when
    the project has no lockfile) and what it locks, whether uv can lock the
    project only by building it, and the override/constraint entries
    grouped by section in declaration order.
    """

    text: str
    base_dir: Path
    lock_text: str | None
    installed: Table
    needs_build: bool
    sections: tuple[tuple[str, tuple[str, ...]], ...]

    @property
    def has_entries(self) -> bool:
        """Whether there is anything to evaluate."""
        return any(items for _, items in self.sections)


def lock_environment(environment: Mapping[str, str]) -> dict[str, str]:
    """The environment to run `uv lock` in, so that it resolves anew.

    With UV_FROZEN, `uv lock` succeeds without resolving, so the copied
    uv.lock, which still has the entry in force, would pass for the
    resolution without it. With UV_LOCKED, any change to the copy fails.
    """
    return {
        name: value
        for name, value in environment.items()
        if name not in ("UV_FROZEN", "UV_LOCKED")
    }


def lock_command(uv: str, project_dir: Path) -> list[str]:
    """The command that has `uv` lock the project in a directory."""
    return [uv, "lock", "--project", str(project_dir), "--no-progress"]


def is_locked(status: int | None) -> bool:
    """Whether `uv lock` locked, by its exit status; None when it has none."""
    return status == 0


def lock_path_beside(pyproject: Path) -> Path:
    """Where the uv.lock of a pyproject.toml is."""
    return pyproject.parent / "uv.lock"


def temporary_prefix(name: str) -> str:
    """What the directory that a file is written anew in starts its name with.

    It is hidden, and tells which file it is for.
    """
    return f".{name}."


def find_targets(
    text: str, base_dir: Path, lock_text: str | None
) -> AuditTargets | ValueError:
    """Collect the override/constraint entries of a pyproject.toml's text.

    Why it cannot be read when it is no TOML, or has no list where the
    entries belong.
    """
    doc = read_toml(text)
    if isinstance(doc, ValueError):
        return doc
    sections: list[tuple[str, tuple[str, ...]]] = []
    for section in FIELDS:
        arr = find_uv_array(doc, section)
        if isinstance(arr, ValueError):
            return arr
        if arr is not None:
            sections.append((section, tuple(entry_text(e) for e in arr)))

    return AuditTargets(
        text=text,
        base_dir=base_dir,
        lock_text=lock_text,
        installed=read_lock(lock_text),
        needs_build=bool(dynamic_build_fields(doc)),
        sections=tuple(sections),
    )
