"""High-level orchestration: audit() and apply_fix().

Wires the pure functions of the `*_logic` modules to actual file I/O,
the `uv lock` subprocess and the index for the CLI.
"""

import os
import shutil
import subprocess
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from http.client import HTTPException
from pathlib import Path

import tomlkit
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

from .analyze_logic import (
    Result,
    classify,
    duplicate_indexes,
    find_resolved_versions,
    is_scoped,
    judge_unlocked,
)
from .audit_logic import (
    AuditReport,
    AuditTargets,
    EntryResult,
    find_targets,
    judge_upper_bound,
)
from .bounds_logic import (
    find_consumers,
    ranges_beyond,
    ranges_in_metadata,
    still_reachable,
)
from .fetch_service import fetch_metadata
from .rewrite_logic import prepare_modified_text, remove_entries
from .scope_logic import combine, depends, judge_unused, missing_extras, read_scope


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


def load_targets(pyproject_path: Path | str) -> AuditTargets:
    """Read a pyproject.toml and collect the override/constraint targets.

    Cheap: parses TOML but does not invoke `uv lock`. Use this when you
    need to know up front how many entries an audit will process.
    """
    path = Path(pyproject_path).resolve()
    text = path.read_text()
    lock_path = path.parent / "uv.lock"
    lock_text = lock_path.read_text() if lock_path.is_file() else None
    return find_targets(text, path.parent, lock_text)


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
    scope = read_scope(entry) if is_scoped(entry) else None
    if scope is None and is_scoped(entry):
        return Result(status="skip", value="(scoped)")
    asked = [entry] if scope is None else [str(r) for r in scope.requirements]
    for each in asked:
        unlocked = judge_unlocked(each, needs_build=targets.needs_build)
        if unlocked is not None:
            return unlocked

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

    if scope is None:
        return _judge_locked(targets, Requirement(entry), lock_doc)
    unused = judge_unused(scope, lock_doc, targets.lock_doc)
    if unused is not None:
        return unused
    return combine(
        [
            (
                req.name,
                _judge_locked(targets, req, lock_doc)
                if depends(scope, lock_doc, req.name)
                else Result("keep", f"(added to {scope.package})"),
            )
            for req in scope.requirements
        ]
    )


def _judge_locked(
    targets: AuditTargets, req: Requirement, lock_doc: Mapping[str, object]
) -> Result:
    """Judge `req` by `lock_doc`, the resolution without it."""
    resolved = find_resolved_versions(lock_doc, req.name)
    installed = find_resolved_versions(targets.lock_doc, req.name)
    # The project itself is locked with a placeholder in place of a dynamic
    # version, so only its own lock tells that the version is not known.
    if resolved is None or installed is None:
        return Result("skip", "(dynamic-metadata)")
    result = classify(req, resolved, installed)
    extras = missing_extras(req, lock_doc) if resolved else []
    if result.status == "prune" and extras:
        return Result("keep", f"{result.value} (adds the extra {', '.join(extras)})")
    if result.status == "prune" and resolved:
        return _check_upper_bound(req, resolved, lock_doc) or result
    return result


def _check_upper_bound(
    req: Requirement,
    resolved: Sequence[Version],
    lock_doc: Mapping[str, object],
) -> Result | None:
    """Why `req` cannot be pruned for what it rules out; None when it can.

    `lock_doc` is the resolution without the entry. What is
    ruled out above it must be out of a range that some package in it declares. uv.lock has
    those ranges only for local packages, so the rest are read from the
    index, and only when the local ones don't settle it.
    """
    beyond = ranges_beyond(req.specifier, resolved)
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

    return judge_upper_bound(resolved, beyond, failed, unavailable)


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
    text = remove_entries(path.read_text(), by_section)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    os.close(fd)
    written = Path(name)
    try:
        written.write_text(text)
        shutil.copymode(path, written)
        written.replace(path)
    except BaseException:
        written.unlink(missing_ok=True)
        raise
