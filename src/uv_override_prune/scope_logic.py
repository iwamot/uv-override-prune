"""Scoped overrides, and what the locked packages ask of each other."""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

from .analyze_logic import (
    Result,
    Status,
    duplicate_indexes,
    find_resolved_versions,
    is_scoped,
    judge_unlocked,
)
from .lock_logic import Table, table, tables, text, texts
from .parse_logic import read_requirement, read_toml, read_version


@dataclass(frozen=True)
class Scope:
    """An override for what one package depends on, and no other package.

    Unlike an override for every package, it also gives the package a
    dependency that it does not declare.
    """

    package: str
    version: Version | None  # None is every version
    requirements: tuple[Requirement, ...]


def read_scope(entry: str) -> Scope | None:
    """The scoped override an entry is, or None when it is none to be read."""
    doc = read_toml(f"entry = {entry}")
    if isinstance(doc, ValueError):
        return None
    scoped = table(doc, "entry")
    package = table(scoped, "package")
    name = text(package, "name")
    listed = scoped.get("dependencies")
    if not name or not isinstance(listed, list):
        return None
    version = read_version(package.get("version"))
    if version is None and "version" in package:
        return None
    asked = [read_requirement(each) for each in texts(scoped, "dependencies")]
    requirements = tuple(req for req in asked if req is not None)
    if len(requirements) < len(listed):
        return None
    return Scope(name, version, requirements)


def read_entry(entry: str, *, needs_build: bool) -> Requirement | Scope | Result:
    """What an entry asks for, or its verdict when no lock could judge it.

    A scoped override gets the first verdict that one of its requirements has.
    """
    if not is_scoped(entry):
        req = read_requirement(entry)
        if req is None:
            return Result("error", "parse error")
        return judge_unlocked(req, needs_build=needs_build) or req
    scope = read_scope(entry)
    if scope is None:
        return Result("skip", "(scoped)")
    for req in scope.requirements:
        verdict = judge_unlocked(req, needs_build=needs_build)
        if verdict is not None:
            return verdict
    return scope


def read_entries(
    entries: Sequence[str], *, needs_build: bool
) -> list[Requirement | Scope | Result]:
    """What each entry of a section asks for, or its verdict without a lock.

    One that restates an earlier entry is prunable; see `duplicate_indexes`.
    """
    duplicates = duplicate_indexes(entries)
    return [
        Result("prune", "(duplicate)")
        if i in duplicates
        else read_entry(entry, needs_build=needs_build)
        for i, entry in enumerate(entries)
    ]


def is_in_force(scope: Scope, lock_doc: Table) -> bool:
    """Whether the package that a scoped override is for is locked."""
    return any(True for _ in _scoped_to(scope, lock_doc))


def judge_unused(scope: Scope, lock_doc: Table, installed: Table) -> Result | None:
    """The verdict of a scoped override that is not in force; None for others.

    `lock_doc` is the resolution without the entry, where the project itself
    has a placeholder for a dynamic version. `installed` is what the project
    locks now, and has no version for it.
    """
    if is_in_force(scope, lock_doc):
        return None
    if find_resolved_versions(installed, scope.package) is None:
        return Result("skip", "(dynamic-metadata)")
    return Result("prune", "(unused)")


def depends(scope: Scope, lock_doc: Table, target: str) -> bool:
    """Whether every locked version of the scope's package needs `target`."""
    return all(
        any(_same(text(edge, "name"), target) for edge in _edges(package))
        for package in _scoped_to(scope, lock_doc)
    )


def missing_extras(req: Requirement, lock_doc: Table) -> list[str]:
    """The extras of an entry that no locked package asks for."""
    asked = {
        canonicalize_name(extra)
        for package in tables(lock_doc, "package")
        for edge in _edges(package)
        if _same(text(edge, "name"), req.name)
        for extra in texts(edge, "extra")
    }
    return sorted(e for e in req.extras if canonicalize_name(e) not in asked)


def combine(judged: Sequence[tuple[str, Result]]) -> Result:
    """The verdict of a scoped override from those of its requirements.

    The entry goes as a whole or not at all, so one requirement that is
    needed keeps it, and one that is not known leaves it open.
    """
    order: tuple[Status, ...] = ("keep", "error", "skip", "prune")
    for status in order:
        told = [f"{name} {r.value}" for name, r in judged if r.status == status]
        if told:
            return Result(status, ", ".join(told))
    return Result("skip", "(scoped)")


def _scoped_to(scope: Scope, lock_doc: Table) -> Iterator[Table]:
    for package in tables(lock_doc, "package"):
        version = read_version(package.get("version"))
        # A local package that declares its version dynamic has none in
        # uv.lock. It may be the one, so the override may be in force.
        if _same(text(package, "name"), scope.package) and (
            scope.version is None or version is None or scope.version == version
        ):
            yield package


def _edges(package: Table) -> Iterator[Table]:
    """What a locked package depends on, with its extras and groups."""
    yield from tables(package, "dependencies")
    for kind in ("optional-dependencies", "dev-dependencies"):
        for listed in table(package, kind):
            yield from tables(table(package, kind), listed)


def _same(name: str, other: str) -> bool:
    """Whether two names are of one package."""
    return canonicalize_name(name) == canonicalize_name(other)
