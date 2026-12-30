"""High-level orchestration: load_targets(), evaluate_section(), apply_fix().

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

from packaging.requirements import Requirement

from .analyze_logic import Result
from .audit_logic import (
    LOCK_TIMEOUT,
    AuditTargets,
    EntryResult,
    find_targets,
    is_locked,
    lock_command,
    lock_environment,
    lock_path_beside,
    temporary_prefix,
)
from .fetch_service import fetch_metadata
from .judge_logic import (
    Open,
    judge_requirement,
    judge_scope,
    next_url,
    not_evaluated,
    read_resolution,
    with_metadata,
)
from .lock_logic import Table
from .rewrite_logic import prepare_modified_text, remove_entries
from .scope_logic import Scope, combine, read_entries


def load_targets(pyproject_path: Path | str) -> AuditTargets:
    """Read a pyproject.toml and collect the override/constraint targets.

    Cheap: parses TOML but does not invoke `uv lock`. Use this when you
    need to know up front how many entries an audit will process.

    Raises ValueError when the file is malformed.
    """
    path = Path(pyproject_path).resolve()
    # uv takes a BOM at the start, which is no TOML.
    text = path.read_text(encoding="utf-8-sig")
    targets = find_targets(text, path.parent, _read_if_file(lock_path_beside(path)))
    if isinstance(targets, ValueError):
        raise targets
    return targets


def _read_if_file(path: Path) -> str | None:
    """The text of a file, None when there is none."""
    if not path.is_file():
        return None
    return path.read_text(encoding="utf-8")


def evaluate_section(
    targets: AuditTargets,
    section_key: str,
    items: Sequence[str],
) -> Iterator[EntryResult]:
    """Evaluate the entries of one section, yielding each with its result.

    Each entry that a lock can judge spawns its own tempdir and `uv lock`
    invocation, so callers can interleave evaluation with progress output.
    """
    asked = read_entries(items, needs_build=targets.needs_build)
    for raw, each in zip(items, asked, strict=True):
        result = (
            each
            if isinstance(each, Result)
            else _evaluate(targets, section_key, raw, each)
        )
        yield EntryResult(section=section_key, entry=raw, result=result)


def _evaluate(
    targets: AuditTargets, section_key: str, entry: str, asked: Requirement | Scope
) -> Result:
    """Evaluate one override/constraint entry against `uv lock`."""
    text = prepare_modified_text(targets.text, section_key, entry, targets.base_dir)
    if isinstance(text, ValueError):
        return not_evaluated(text)
    try:
        locked = _lock_copy(text, targets.lock_text)
    except (OSError, UnicodeDecodeError) as e:
        return not_evaluated(e)
    lock_doc = read_resolution(locked)
    if isinstance(lock_doc, Result):
        return lock_doc
    return _judge(asked, lock_doc, targets.installed)


def _lock_copy(text: str, lock_text: str | None) -> str | None:
    """What `uv lock` makes of a pyproject.toml's text; None when it fails.

    The project's `uv.lock` is copied beside it when it exists:
    `uv lock` keeps the versions already locked wherever it can, so the
    verdict matches what `uv lock` does after `--fix` in the real project
    rather than a from-scratch resolution that upgrades everything.
    """
    # A copy that cannot be removed says nothing about the entry.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        project_dir = Path(tmp)
        pyproject = project_dir / "pyproject.toml"
        lock_path = lock_path_beside(pyproject)
        pyproject.write_text(text, encoding="utf-8")
        if lock_text is not None:
            lock_path.write_text(lock_text, encoding="utf-8")
        if not is_locked(_run_uv_lock(project_dir)):
            return None
        return lock_path.read_text(encoding="utf-8")


def _run_uv_lock(project_dir: Path) -> int | None:
    """The exit status of `uv lock` in a directory.

    None when there is no uv, or it cannot be run or takes too long.
    """
    uv_bin = shutil.which("uv")
    if uv_bin is None:
        return None
    try:
        completed = subprocess.run(  # noqa: S603
            lock_command(uv_bin, project_dir),
            capture_output=True,
            timeout=LOCK_TIMEOUT,
            check=False,
            env=lock_environment(os.environ),
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    return completed.returncode


def _judge(asked: Requirement | Scope, lock_doc: Table, installed: Table) -> Result:
    """Judge an entry by `lock_doc`, the resolution without it."""
    if isinstance(asked, Requirement):
        return _settle(judge_requirement(asked, lock_doc, installed))
    judged = judge_scope(asked, lock_doc, installed)
    if isinstance(judged, Result):
        return judged
    return combine([(name, _settle(each)) for name, each in judged])


def _settle(judged: Result | Open) -> Result:
    """Download metadata for as long as the verdict waits for some."""
    while isinstance(judged, Open):
        judged = with_metadata(judged, _download(next_url(judged)))
    return judged


def _download(url: str | None) -> bytes | Exception | None:
    """The metadata at a URL, None when it is not served, or what failed."""
    if url is None:
        return None
    try:
        return fetch_metadata(url)
    except (OSError, HTTPException, ValueError) as e:
        return e


def apply_fix(
    pyproject_path: Path | str,
    by_section: Mapping[str, Sequence[str]],
) -> None:
    """Remove the given entries from pyproject.toml in place.

    Comments and formatting on untouched lines are preserved by tomlkit,
    and so are the line endings, which reading or writing as text would
    change.
    The new text is written beside the file and then put in its place, so
    a write that stops partway, as on a full disk, leaves the file as it
    was.

    Raises ValueError when the file no longer has the entries.
    """
    path = Path(pyproject_path).resolve()
    text = remove_entries(path.read_bytes().decode(), by_section)
    if isinstance(text, ValueError):
        raise text
    # Once the new file is in its place, an empty directory that cannot be
    # removed is no failure of the fix.
    with tempfile.TemporaryDirectory(
        dir=path.parent, prefix=temporary_prefix(path.name), ignore_cleanup_errors=True
    ) as tmp:
        written = Path(tmp) / path.name
        written.write_bytes(text.encode())
        shutil.copymode(path, written)
        written.replace(path)
