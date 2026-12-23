"""High-level orchestration: audit() and apply_fix().

Wires the pure logic in `analyze` and `rewrite` to actual file I/O
and the `uv lock` subprocess for the CLI.
"""

import os
import shutil
import subprocess
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property
from http.client import HTTPException
from pathlib import Path

import tomlkit
from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version
from tomlkit.items import InlineTable, Item

from .analyze import (
    Result,
    classify,
    duplicate_indexes,
    find_resolved_versions,
    is_scoped,
    is_supported,
)
from .bounds import (
    find_consumers,
    ranges_beyond,
    ranges_in_metadata,
    still_reachable,
)
from .fetch import fetch_metadata
from .rewrite import (
    dynamic_build_fields,
    get_uv_array,
    prepare_modified_text,
    remove_entries,
)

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


def _run_uv_lock(project_dir: Path) -> bool:
    # The CLI refuses to start without uv; this check covers callers that
    # reach `audit()` directly.
    uv_bin = shutil.which("uv")
    if uv_bin is None:
        return False
    try:
        completed = subprocess.run(  # noqa: S603
            [uv_bin, "lock", "--project", str(project_dir), "--no-progress"],
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return False
    return completed.returncode == 0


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


def load_targets(pyproject_path: Path | str) -> AuditTargets:
    """Read a pyproject.toml and collect the override/constraint targets.

    Cheap: parses TOML but does not invoke `uv lock`. Use this when you
    need to know up front how many entries an audit will process.
    """
    path = Path(pyproject_path).resolve()
    text = path.read_text()
    doc = tomlkit.parse(text)
    base_dir = path.parent
    lock_path = base_dir / "uv.lock"
    lock_text = lock_path.read_text() if lock_path.is_file() else None

    sections: list[tuple[str, tuple[str, ...]]] = []
    for section in FIELDS:
        try:
            arr = get_uv_array(doc, section)
        except (KeyError, TypeError):
            continue
        sections.append((section, tuple(_entry_text(e) for e in arr)))

    return AuditTargets(
        text=text,
        base_dir=base_dir,
        lock_text=lock_text,
        sections=tuple(sections),
    )


def _entry_text(item: Item) -> str:
    """The text an entry is shown and matched by.

    A string entry is its requirement. A scoped override is a table, so
    it is kept as written in pyproject.toml.
    """
    if isinstance(item, InlineTable):
        return item.as_string()
    return str(item)


def evaluate_entry(
    targets: AuditTargets,
    section_key: str,
    entry: str,
) -> Result:
    """Evaluate one override/constraint entry against `uv lock`.

    Returns a Result with one of the four statuses (prune/keep/skip/error).
    Each call spawns its own tempdir and `uv lock` invocation, so callers
    can interleave evaluation with progress output.

    The project's `uv.lock` is copied into the tempdir when it exists:
    `uv lock` keeps the versions already locked wherever it can, so the
    verdict matches what `uv lock` does after `--fix` in the real project
    rather than a from-scratch resolution that upgrades everything.
    """
    if is_scoped(entry):
        return Result(status="skip", value="(scoped)")

    try:
        req = Requirement(entry)
    except InvalidRequirement:
        return Result(status="error", value="parse error")

    if not is_supported(req):
        return Result(status="skip", value="(unsupported-specifier)")

    if req.marker is not None:
        return Result(status="skip", value="(has-marker)")

    if targets.needs_build:
        return Result(status="skip", value="(dynamic-metadata)")

    modified_text = prepare_modified_text(
        targets.text,
        section_key,
        entry,
        targets.base_dir,
    )

    try:
        # A copy that cannot be removed says nothing about the entry.
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "pyproject.toml").write_text(modified_text)
            if targets.lock_text is not None:
                (tmp_path / "uv.lock").write_text(targets.lock_text)
            if not _run_uv_lock(tmp_path):
                return Result(status="error", value="lock failed")
            lock_doc = tomlkit.parse((tmp_path / "uv.lock").read_text())
    except OSError as e:
        return Result(status="error", value=f"(temporary copy failed: {e.strerror})")

    resolved = find_resolved_versions(lock_doc, req.name)
    installed = find_resolved_versions(targets.lock_doc, req.name)
    result = classify(req, resolved, installed)
    if result.status == "prune" and resolved:
        return _check_upper_bound(req, resolved, lock_doc) or result
    return result


def _check_upper_bound(
    req: Requirement,
    resolved: Sequence[Version],
    lock_doc: Mapping[str, object],
) -> Result | None:
    """Why `req` cannot be pruned for its upper bound; None when it can.

    `lock_doc` is the resolution without the entry. Each upper bound must
    be enforced by a range that some package in it declares. uv.lock has
    those ranges only for local packages, so the rest are read from the
    index, and only when the local ones don't settle it.
    """
    beyond = ranges_beyond(req.specifier)
    consumers = find_consumers(lock_doc, req.name) if beyond else []
    for consumer in consumers:
        if consumer.ranges is not None:
            beyond = still_reachable(consumer.ranges, beyond)

    unavailable: list[str] = []
    failed: list[str] = []
    for consumer in consumers:
        if not beyond:
            break
        if consumer.ranges is not None:
            continue
        url = consumer.metadata_url
        try:
            text = None if url is None else fetch_metadata(url)
        except (OSError, HTTPException):
            failed.append(consumer.name)
            continue
        if text is None:
            unavailable.append(consumer.name)
            continue
        ranges = ranges_in_metadata(text, canonicalize_name(req.name))
        beyond = still_reachable(ranges, beyond)

    if not beyond:
        return None
    if failed:
        return Result("error", f"(metadata fetch failed: {', '.join(failed)})")
    if unavailable:
        return Result("skip", f"(no metadata: {', '.join(unavailable)})")
    versions = ", ".join(str(v) for v in sorted(set(resolved)))
    return Result("keep", f"{versions} (may go past the upper bound later)")


def evaluate_section(
    targets: AuditTargets,
    section_key: str,
    items: Sequence[str],
) -> Iterator[Result]:
    """Evaluate the entries of one section, yielding a Result per entry.

    Entries that restate an earlier entry in the same section are
    prunable as "(duplicate)" without running `uv lock`; see
    `duplicate_indexes`.
    """
    duplicates = duplicate_indexes(items)
    for i, raw in enumerate(items):
        if i in duplicates:
            yield Result(status="prune", value="(duplicate)")
        else:
            yield evaluate_entry(targets, section_key, raw)


def audit(pyproject_path: Path | str) -> AuditReport:
    """Audit a pyproject.toml for redundant override/constraint entries.

    Iterates over the entries in `[tool.uv].override-dependencies` and
    `constraint-dependencies`, running `uv lock` once per entry to check
    whether the natural resolution still satisfies it and can't go past
    its upper bound later.
    """
    targets = load_targets(pyproject_path)
    entries: list[EntryResult] = []
    for section, items in targets.sections:
        results = evaluate_section(targets, section, items)
        for raw, result in zip(items, results, strict=True):
            entries.append(
                EntryResult(section=section, entry=raw, result=result),
            )
    return AuditReport(entries=tuple(entries))


def apply_fix(
    pyproject_path: Path | str,
    by_section: dict[str, list[str]],
) -> None:
    """Remove the given entries from pyproject.toml in place.

    Comments and formatting on untouched lines are preserved by tomlkit.
    The new text is written beside the file and then put in its place, so
    a write that stops partway, as on a full disk, leaves the file as it
    was.
    """
    path = Path(pyproject_path).resolve()
    doc = tomlkit.parse(path.read_text())
    remove_entries(doc, by_section)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    os.close(fd)
    written = Path(name)
    try:
        written.write_text(tomlkit.dumps(doc))
        shutil.copymode(path, written)
        written.replace(path)
    except BaseException:
        written.unlink(missing_ok=True)
        raise
