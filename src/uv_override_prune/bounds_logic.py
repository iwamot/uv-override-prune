"""Pure analysis of upper bounds: what keeps a package below one.

An upper bound that only an override or constraint enforces is still doing
its job, even while no published version crosses it. These functions find
the declared ranges that would enforce it in the entry's place.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import cast

from packaging.metadata import parse_email
from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import Specifier, SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import Version

Table = Mapping[str, object]


@dataclass(frozen=True)
class Consumer:
    """A locked package that depends on the target in every environment."""

    name: str
    # The ranges it declares for the target, at least one of which is in
    # force in any environment. None when they are not known from uv.lock.
    ranges: tuple[SpecifierSet, ...] | None
    # Where the core metadata that declares them is served, if known.
    metadata_url: str | None


def ranges_beyond(
    specifiers: SpecifierSet, resolved: Sequence[Version]
) -> list[SpecifierSet]:
    """What `specifiers` rules out above the versions that are resolved.

    `<3` and `~=2.1` both give `>=3.dev0`, and `==2.5.0` gives `>2.5.0`.
    `!=2.6` gives `==2.6` while a lower version is resolved, and nothing
    otherwise, as a resolution only moves up from there.
    """
    beyond = [_beyond(s) for s in specifiers if s.operator != "!="]
    excluded = [_excluded_above(s, resolved) for s in specifiers if s.operator == "!="]
    return [SpecifierSet(b) for b in (*beyond, *excluded) if b is not None]


def _excluded_above(spec: Specifier, resolved: Sequence[Version]) -> str | None:
    if spec.version.endswith(".*"):
        version = Version(spec.version.removesuffix(".*"))
        past = SpecifierSet(_from_next(version.epoch, version.release))
        above = any(not past.contains(v, prereleases=True) for v in resolved)
    else:
        above = any(Version(spec.version) > v for v in resolved)
    return f"=={spec.version}" if above else None


def _beyond(spec: Specifier) -> str | None:
    if spec.operator in {">=", ">"}:
        return None
    if spec.operator == "~=":
        version = Version(spec.version)
        return _from_next(version.epoch, version.release[:-1])
    if spec.version.endswith(".*"):
        version = Version(spec.version.removesuffix(".*"))
        return _from_next(version.epoch, version.release)
    version = Version(spec.version)
    if spec.operator != "<":
        # A local version label is only allowed with `==`.
        return f">{version.public}"
    # `<3` excludes the pre-releases of 3 as well.
    return f">={version}" if version.is_prerelease else f">={version.public}.dev0"


def _from_next(epoch: int, release: Sequence[int]) -> str:
    """The range from the first version after every `release.*`."""
    following = (*release[:-1], release[-1] + 1)
    return f">={epoch}!{'.'.join(map(str, following))}.dev0"


def still_reachable(
    ranges: Sequence[SpecifierSet], beyond: Iterable[SpecifierSet]
) -> list[SpecifierSet]:
    """The members of `beyond` that some range in `ranges` can still reach.

    Without any range, nothing limits the versions and all are reachable.
    """
    return [
        b
        for b in beyond
        if not ranges or not all((r & b).is_unsatisfiable() for r in ranges)
    ]


def ranges_in_metadata(data: bytes, target: str) -> tuple[SpecifierSet, ...] | None:
    """The ranges that a core metadata document declares for `target`.

    None when they cannot be read. The document is taken as bytes because
    old ones may have text that is not UTF-8, often in the author's name.
    """
    raw, unparsed = parse_email(data)
    if "requires-dist" in unparsed:
        return None
    return _ranges_in_requirements(raw.get("requires_dist", []), target)


# The package that a requirement is about, also when the rest is malformed.
_LEADING_NAME = re.compile(r"\s*([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)")


def _ranges_in_requirements(
    requirements: Iterable[str], target: str
) -> tuple[SpecifierSet, ...] | None:
    """The ranges for `target`, or None when a line about it cannot be read.

    Packages from before PEP 440 declare ranges such as `(>dev)`.
    """
    parsed: list[Requirement] = []
    for line in requirements:
        try:
            parsed.append(Requirement(line))
        except InvalidRequirement:
            name = _LEADING_NAME.match(line)
            if name is None or canonicalize_name(name[1]) == target:
                return None
    return _ranges_in_force(
        (r.specifier, r.marker is not None)
        for r in parsed
        if canonicalize_name(r.name) == target
    )


def _ranges_in_force(
    lines: Iterable[tuple[SpecifierSet, bool]],
) -> tuple[SpecifierSet, ...]:
    """Reduce (range, has marker) lines to ranges of which one is in force.

    Lines without a marker apply together everywhere. When there are none,
    the markers of a dependency that applies everywhere must cover every
    environment between them, so one of the marked lines is in force.
    """
    rows = list(lines)
    unmarked = [spec for spec, marked in rows if not marked]
    if not unmarked:
        return tuple(spec for spec, _ in rows)
    combined = SpecifierSet()
    for spec in unmarked:
        combined &= spec
    return (combined,)


def find_consumers(lock_doc: Table, pkg: str) -> list[Consumer]:
    """The packages whose declared range for `pkg` always applies.

    Only dependencies reached from the project without an environment
    marker count. A range declared behind a marker says nothing about the
    other environments.

    Empty when another override targets `pkg`: it replaces the declared
    ranges. Remaining constraints are not counted either, because they may
    be pruned in the same run on the strength of this entry.
    """
    target = canonicalize_name(pkg)
    manifest = _table(lock_doc, "manifest")
    if any(_mentions(o, target) for o in _tables(manifest, "overrides")):
        return []

    groups = _table(manifest, "dependency-groups")
    # Groups of a pyproject.toml without [project] belong to no package.
    project_groups: Table = {
        "name": "(dependency-groups)",
        "dev-dependencies": groups,
        "metadata": {"requires-dev": groups},
    }
    packages = [*_tables(lock_doc, "package"), project_groups]
    by_name: dict[str, list[int]] = {}
    for i, p in enumerate(packages):
        by_name.setdefault(_name(p), []).append(i)
    members = {
        canonicalize_name(str(m)) for m in cast(list[str], manifest.get("members", []))
    }
    roots = {
        i
        for i, p in enumerate(packages)
        if p is project_groups or _name(p) in members or _is_project(p)
    }
    # Conflicting extras and groups are locked apart from each other, so a
    # range in one of them does not hold for the rest.
    joint = "conflicts" not in lock_doc

    pending = [(i, "") for i in roots]
    if joint:
        for i in roots:
            extras = _table(packages[i], "optional-dependencies")
            pending += [(i, extra) for extra in extras]
    seen: set[tuple[int, str]] = set()
    consumers: set[int] = set()
    while pending:
        node = pending.pop()
        if node in seen:
            continue
        seen.add(node)
        index, extra = node
        package = packages[index]
        if extra:
            edges = _tables(_table(package, "optional-dependencies"), extra)
        else:
            edges = _tables(package, "dependencies")
            if index in roots and joint:
                dev = _table(package, "dev-dependencies")
                edges += [e for group in dev for e in _tables(dev, group)]
        for edge in edges:
            if "marker" in edge:
                continue
            if _name(edge) == target:
                consumers.add(index)
            for i in by_name[_name(edge)]:
                if edge.get("version") in (None, packages[i].get("version")):
                    pending.append((i, ""))
                    chosen = cast(list[str], edge.get("extra", []))
                    pending += [(i, str(e)) for e in chosen]
    return [
        _consumer(packages[i], manifest, target, with_groups=i in roots and joint)
        for i in sorted(consumers)
    ]


def _consumer(
    package: Table, manifest: Table, target: str, *, with_groups: bool
) -> Consumer:
    name = str(package["name"])
    for override in _tables(manifest, "dependency-metadata"):
        if _name(override) == _name(package) and (
            override.get("version") in (None, package.get("version"))
        ):
            declared = cast(list[str], override.get("requires-dist", []))
            return Consumer(name, _ranges_in_requirements(declared, target), None)
    if "metadata" in package:
        metadata = _table(package, "metadata")
        lines = _tables(metadata, "requires-dist")
        if with_groups:
            dev = _table(metadata, "requires-dev")
            lines += [line for group in dev for line in _tables(dev, group)]
        return Consumer(
            name,
            _ranges_in_force(
                (SpecifierSet(str(line.get("specifier", ""))), "marker" in line)
                for line in lines
                if _name(line) == target
            ),
            None,
        )
    urls = [str(w.get("url", "")) for w in _tables(package, "wheels")]
    served = [f"{url}.metadata" for url in urls if url.startswith("https://")]
    return Consumer(name, None, served[0] if served else None)


def _mentions(override: Table, target: str) -> bool:
    """Whether an override, scoped to a package or not, sets `target`."""
    if "package" in override:
        return any(_name(d) == target for d in _tables(override, "dependencies"))
    return _name(override) == target


def _is_project(package: Table) -> bool:
    source = _table(package, "source")
    return "." in (source.get("virtual"), source.get("editable"))


def _name(table: Table) -> str:
    return canonicalize_name(str(table["name"]))


def _table(parent: Table, key: str) -> Table:
    return cast(Table, parent.get(key, {}))


def _tables(parent: Table, key: str) -> list[Table]:
    return list(cast(Sequence[Table], parent.get(key, [])))
