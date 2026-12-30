"""Pure analysis: requirement parsing, classification, version lookup.

These functions operate on in-memory data structures (Requirement, Version,
parsed TOML documents) and have no dependency on file I/O or subprocesses.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

from .lock_logic import Table, tables, text
from .parse_logic import read_requirement, read_version

type Status = Literal["prune", "keep", "skip", "error"]


@dataclass(frozen=True)
class Result:
    """The classification verdict for a single override/constraint entry."""

    status: Status
    value: str  # resolved version, "(unused)", "(scoped)", or error tag


def is_scoped(entry: str) -> bool:
    """True if `entry` is a scoped override table rather than a requirement.

    `find_targets` keeps a table entry as its inline-table text, and a
    PEP 508 requirement cannot start with `{`.
    """
    return entry.startswith("{")


def is_supported(req: Requirement) -> bool:
    """True if the specifier says which versions are allowed by their order.

    `===` compares text instead.
    """
    ops = {spec.operator for spec in req.specifier}
    return bool(ops) and ops <= {">=", ">", "<=", "<", "==", "~=", "!="}


def judge_unlocked(req: Requirement, *, needs_build: bool) -> Result | None:
    """The verdict of a requirement that no lock could judge; None for others.

    `needs_build` tells that uv can lock the project only by building it.
    """
    if not is_supported(req):
        return Result(status="skip", value="(unsupported-specifier)")
    if req.marker is not None:
        return Result(status="skip", value="(has-marker)")
    if needs_build:
        return Result(status="skip", value="(dynamic-metadata)")
    return None


def is_same_requirement(raw: str, req: Requirement) -> bool:
    """True if `raw` parses to a Requirement equal to `req`.

    packaging's equality normalises the name and canonicalises versions,
    so `Click >= 8.0.0` matches `click>=8.0`. Unparsable text matches
    nothing.
    """
    return read_requirement(raw) == req


def duplicate_indexes(entries: Sequence[str]) -> frozenset[int]:
    """Indexes of entries that restate an earlier entry in the same list.

    A later copy is always prunable: the first occurrence carries the
    bound, and its own verdict is computed with every copy removed, so
    the copies never shadow each other. Unparsable entries never match
    anything.
    """
    seen: set[Requirement] = set()
    out: set[int] = set()
    for i, raw in enumerate(entries):
        req = read_requirement(raw)
        if req is None:
            continue
        if req in seen:
            out.add(i)
        seen.add(req)
    return frozenset(out)


def classify(
    req: Requirement,
    resolved: Sequence[Version] | None,
    installed: Sequence[Version] | None = (),
    missing_extras: Sequence[str] = (),
) -> Result:
    """Decide redundant/needed status given a Requirement and resolved Versions.

    `resolved` is empty when the package is not present in the resolution
    (i.e. nothing depends on it, so the override was vacuous). It holds
    several versions when uv forked the resolution on environment markers
    and locked a different version per fork; the entry is redundant only
    if every fork satisfies it, and the value lists the versions that
    decided the verdict.

    `installed` is what the project locks now. When removing the entry
    would lower it, the value shows both sides.

    Either is None when a version in it is not known. The project itself is
    resolved with a placeholder in place of a dynamic version, so only
    `installed` tells that about it.

    `missing_extras` are those of the entry that nothing else asks for, so
    removing it would remove what they install.
    """
    if resolved is None or installed is None:
        return Result(status="skip", value="(dynamic-metadata)")
    if not resolved:
        return Result(status="prune", value="(unused)")
    unsatisfied = [
        v for v in resolved if not req.specifier.contains(str(v), prereleases=True)
    ]
    if unsatisfied:
        return Result(status="keep", value=join_versions(unsatisfied))
    value = join_versions(resolved)
    if installed and (min(resolved) < min(installed) or max(resolved) < max(installed)):
        value = f"{join_versions(installed)} -> {value} (downgrade)"
    if missing_extras:
        value = f"{value} (adds the extra {', '.join(missing_extras)})"
        return Result(status="keep", value=value)
    return Result(status="prune", value=value)


def join_versions(versions: Sequence[Version]) -> str:
    """The versions as one text, each once and from the lowest."""
    return ", ".join(str(v) for v in sorted(set(versions)))


def find_resolved_versions(lock_doc: Table, pkg: str) -> list[Version] | None:
    """Find every resolved version of `pkg` in a parsed uv.lock document.

    A package appears once per fork it was resolved differently in, so
    the list has one entry per `[[package]]` table with that name, in
    lock order. Package names are normalised per PEP 503.

    None when one of them has no version recorded, as for a workspace
    member that declares its version dynamic: only a build tells it.
    """
    target = canonicalize_name(pkg)
    found = [
        read_version(entry.get("version"))
        for entry in tables(lock_doc, "package")
        if canonicalize_name(text(entry, "name")) == target
    ]
    known = [version for version in found if version is not None]
    return known if len(known) == len(found) else None
