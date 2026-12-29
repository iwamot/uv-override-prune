"""What an audit is given and what it reports, without any I/O."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

import tomlkit
from packaging.specifiers import SpecifierSet
from packaging.version import Version

from .analyze_logic import Result, join_versions
from .rewrite_logic import dynamic_build_fields, entry_text, get_uv_array

FIELDS = ("override-dependencies", "constraint-dependencies")


@dataclass(frozen=True)
class EntryResult:
    """The audit outcome for a single override/constraint entry."""

    section: str  # "override-dependencies" | "constraint-dependencies"
    entry: str
    result: Result

    @property
    def status(self) -> str:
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

    def exit_code(self, *, fixed: bool) -> int:
        """Process exit code for this report.

        An entry that could not be evaluated means the audit is incomplete,
        which outranks everything else: a clean-looking run that skipped its
        checks must not pass CI.
        """
        if self.errors():
            return 2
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
    the project has no lockfile), and the override/constraint entries
    grouped by section in declaration order.
    """

    text: str
    base_dir: Path
    lock_text: str | None
    sections: tuple[tuple[str, tuple[str, ...]], ...]

    @property
    def has_entries(self) -> bool:
        """Whether there is anything to evaluate."""
        return any(items for _, items in self.sections)

    @cached_property
    def needs_build(self) -> bool:
        """Whether uv can lock the project only by building it.

        The same for every entry, so the TOML is parsed once per audit.
        """
        return bool(dynamic_build_fields(tomlkit.parse(self.text)))

    @cached_property
    def lock_doc(self) -> Mapping[str, object]:
        """The project's parsed `uv.lock`; empty without a lockfile."""
        return tomlkit.parse(self.lock_text or "")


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


def find_targets(text: str, base_dir: Path, lock_text: str | None) -> AuditTargets:
    """Collect the override/constraint entries of a pyproject.toml's text."""
    doc = tomlkit.parse(text)
    sections: list[tuple[str, tuple[str, ...]]] = []
    for section in FIELDS:
        try:
            arr = get_uv_array(doc, section)
        except (KeyError, TypeError):
            continue
        sections.append((section, tuple(entry_text(e) for e in arr)))

    return AuditTargets(
        text=text,
        base_dir=base_dir,
        lock_text=lock_text,
        sections=tuple(sections),
    )


def judge_upper_bound(
    resolved: Sequence[Version],
    beyond: Sequence[SpecifierSet],
    failed: Sequence[str],
    unavailable: Sequence[str],
) -> Result | None:
    """Why an entry cannot be pruned for what it rules out; None when it can.

    `beyond` is what is past the bound and still reachable without the entry.
    `failed` and `unavailable` name the packages whose ranges are not known,
    and might rule it out: those whose metadata could not be downloaded, and
    those that have none on the index or none that can be read.
    """
    if not beyond:
        return None
    if failed:
        return Result("error", f"(metadata fetch failed: {', '.join(failed)})")
    if unavailable:
        return Result("skip", f"(no metadata: {', '.join(unavailable)})")
    versions = join_versions(resolved)
    # Only a version that `!=` excludes gives a range of that one version.
    if all(s.operator == "==" for b in beyond for s in b):
        return Result("keep", f"{versions} (may reach an excluded version later)")
    return Result("keep", f"{versions} (may go past the upper bound later)")
