"""Scoped overrides, and what the locked packages ask of each other."""

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import cast

import tomlkit
from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version
from tomlkit.exceptions import ParseError

from .analyze_logic import Result, find_resolved_versions, is_scoped, judge_unlocked

Table = Mapping[str, object]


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
    try:
        table = tomlkit.parse(f"entry = {entry}").unwrap()["entry"]
        package = table["package"]
        version = package.get("version")
        requirements = tuple(Requirement(d) for d in table["dependencies"])
        return Scope(
            package=str(package["name"]),
            version=None if version is None else Version(version),
            requirements=requirements,
        )
    except (
        ParseError,
        KeyError,
        TypeError,
        AttributeError,
        InvalidRequirement,
        InvalidVersion,
    ):
        return None


def read_entry(entry: str, *, needs_build: bool) -> Requirement | Scope | Result:
    """What an entry asks for, or its verdict when no lock could judge it.

    A scoped override gets the first verdict that one of its requirements has.
    """
    if not is_scoped(entry):
        verdict = judge_unlocked(entry, needs_build=needs_build)
        return Requirement(entry) if verdict is None else verdict
    scope = read_scope(entry)
    if scope is None:
        return Result("skip", "(scoped)")
    for req in scope.requirements:
        verdict = judge_unlocked(str(req), needs_build=needs_build)
        if verdict is not None:
            return verdict
    return scope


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
        any(_same(edge["name"], target) for edge in _edges(package))
        for package in _scoped_to(scope, lock_doc)
    )


def missing_extras(req: Requirement, lock_doc: Table) -> list[str]:
    """The extras of an entry that no locked package asks for."""
    asked = {
        canonicalize_name(str(extra))
        for package in _tables(lock_doc, "package")
        for edge in _edges(package)
        if _same(edge["name"], req.name)
        for extra in cast(Sequence[object], edge.get("extra", []))
    }
    return sorted(e for e in req.extras if canonicalize_name(e) not in asked)


def combine(judged: Sequence[tuple[str, Result]]) -> Result:
    """The verdict of a scoped override from those of its requirements.

    The entry goes as a whole or not at all, so one requirement that is
    needed keeps it, and one that is not known leaves it open.
    """
    for status in ("keep", "error", "skip", "prune"):
        told = [f"{name} {r.value}" for name, r in judged if r.status == status]
        if told:
            return Result(status, ", ".join(told))
    return Result("skip", "(scoped)")


def _scoped_to(scope: Scope, lock_doc: Table) -> Iterator[Table]:
    for package in _tables(lock_doc, "package"):
        if _same(package["name"], scope.package) and (
            scope.version is None
            # A local package that declares its version dynamic has none in
            # uv.lock. It may be the one, so the override may be in force.
            or "version" not in package
            or scope.version == Version(str(package["version"]))
        ):
            yield package


def _edges(package: Table) -> Iterator[Table]:
    """What a locked package depends on, with its extras and groups."""
    yield from _tables(package, "dependencies")
    for kind in ("optional-dependencies", "dev-dependencies"):
        for listed in cast(Mapping[str, Sequence[Table]], package.get(kind, {})):
            yield from _tables(cast(Table, package[kind]), listed)


def _same(name: object, other: str) -> bool:
    return canonicalize_name(str(name)) == canonicalize_name(other)


def _tables(parent: Table, key: str) -> Sequence[Table]:
    return cast(Sequence[Table], parent.get(key, []))
