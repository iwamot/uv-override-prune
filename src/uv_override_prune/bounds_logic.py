"""Pure analysis of upper bounds: what keeps a package below one.

An upper bound that only an override or constraint enforces is still doing
its job, even while no published version crosses it. These functions find
the declared ranges that would enforce it in the entry's place.
"""

import re
from collections.abc import Iterable, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass

from packaging.metadata import parse_email
from packaging.requirements import Requirement
from packaging.specifiers import Specifier, SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import Version

from .lock_logic import Table, table, tables, text, texts
from .parse_logic import read_requirement, read_specifiers, read_version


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
    beyond = [_beyond(s) for s in specifiers]
    excluded = [_excluded_above(s, resolved) for s in specifiers]
    return [SpecifierSet(b) for b in (*beyond, *excluded) if b is not None]


def _excluded_above(spec: Specifier, resolved: Sequence[Version]) -> str | None:
    """What `!=` excludes while a lower version is resolved; None otherwise."""
    version = _limit_of(spec)
    if spec.operator != "!=" or version is None:
        return None
    if spec.version.endswith(".*"):
        past = SpecifierSet(_from_next(version.epoch, version.release))
        above = any(not past.contains(v, prereleases=True) for v in resolved)
    else:
        above = any(version > v for v in resolved)
    return f"=={spec.version}" if above else None


def _beyond(spec: Specifier) -> str | None:
    """The range above a limit; None for one that has nothing above it.

    `===` and `!=` limit no order.
    """
    version = _limit_of(spec)
    if version is None:
        return None
    match spec.operator:
        case "~=":
            return _from_next(version.epoch, version.release[:-1])
        case "==" if spec.version.endswith(".*"):
            return _from_next(version.epoch, version.release)
        case "==" | "<=":
            # A local version label is only allowed with `==`.
            return f">{version.public}"
        case "<":
            # `<3` excludes the pre-releases of 3 as well.
            past = version.public if version.is_prerelease else f"{version.public}.dev0"
            return f">={past}"
        case _:
            return None


def _limit_of(spec: Specifier) -> Version | None:
    """The version that a limit names, None for a text that is none."""
    return read_version(spec.version.removesuffix(".*"))


def _from_next(epoch: int, release: Sequence[int]) -> str:
    """The range from the first version after every `release.*`.

    Without a release, that is every version of the epoch.
    """
    if not release:
        return f">={epoch + 1}!0.dev0"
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
    One without a name is no metadata, such as a page to sign in that the
    download was sent on to.
    """
    raw, unparsed = parse_email(data)
    if "name" not in raw or "requires-dist" in unparsed:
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
        req = read_requirement(line)
        if req is not None:
            parsed.append(req)
            continue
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


# A locked package, by where it is listed, or one of its extras.
type _Node = tuple[int, str]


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
    manifest = table(lock_doc, "manifest")
    if any(_mentions(o, target) for o in tables(manifest, "overrides")):
        return []
    packages = [*tables(lock_doc, "package"), _project_groups(manifest)]
    members = {canonicalize_name(m) for m in texts(manifest, "members")}
    roots = {i for i, p in enumerate(packages) if _name(p) in members or _is_project(p)}
    # Conflicting extras and groups are locked apart from each other, so a
    # range in one of them does not hold for the rest.
    grouped = roots if "conflicts" not in lock_doc else set()
    consumers = {
        i
        for i, extra in _reached(packages, roots, grouped)
        for edge in _plain_edges(packages[i], extra, with_groups=i in grouped)
        if _name(edge) == target
    }
    return [
        _consumer(packages[i], manifest, target, with_groups=i in grouped)
        for i in sorted(consumers)
    ]


def _project_groups(manifest: Table) -> Table:
    """The groups of a pyproject.toml without [project] as a package.

    uv.lock lists them apart, as they belong to no package.
    """
    groups = table(manifest, "dependency-groups")
    return {
        "name": "(dependency-groups)",
        "source": {"virtual": "."},
        "dev-dependencies": groups,
        "metadata": {"requires-dev": groups},
    }


def _reached(
    packages: Sequence[Table], roots: AbstractSet[int], grouped: AbstractSet[int]
) -> set[_Node]:
    """What is installed in every environment.

    That is what `roots` lead to without a marker. Those in `grouped` count
    with their extras and groups.
    """
    by_name: dict[str, list[int]] = {}
    for i, package in enumerate(packages):
        by_name.setdefault(_name(package), []).append(i)
    pending = [(i, "") for i in roots]
    for i in grouped:
        pending += [(i, x) for x in table(packages[i], "optional-dependencies")]
    seen: set[_Node] = set()
    while pending:
        node = pending.pop()
        if node in seen:
            continue
        seen.add(node)
        index, extra = node
        for edge in _plain_edges(packages[index], extra, with_groups=index in grouped):
            for i in by_name.get(_name(edge), []):
                if _is_of_version(edge, packages[i]):
                    pending += [(i, ""), *((i, x) for x in texts(edge, "extra"))]
    return seen


def _plain_edges(package: Table, extra: str, *, with_groups: bool) -> list[Table]:
    """What a package, or an extra of it, depends on without a marker."""
    if extra:
        edges = tables(table(package, "optional-dependencies"), extra)
    else:
        edges = tables(package, "dependencies")
        if with_groups:
            edges += _in_groups(table(package, "dev-dependencies"))
    return [edge for edge in edges if "marker" not in edge]


def _in_groups(groups: Table) -> list[Table]:
    """What all the dependency groups list."""
    return [each for group in groups for each in tables(groups, group)]


def _is_of_version(named: Table, package: Table) -> bool:
    """Whether what names a package means it in the version it is locked in.

    It names a version only where that is needed to tell.
    """
    return named.get("version") in (None, package.get("version"))


def _consumer(
    package: Table, manifest: Table, target: str, *, with_groups: bool
) -> Consumer:
    """What is known of the ranges that a package declares for `target`."""
    name = text(package, "name")
    given = _given_metadata(package, manifest)
    if given is not None:
        declared = texts(given, "requires-dist")
        return Consumer(name, _ranges_in_requirements(declared, target), None)
    if "metadata" in package:
        metadata = table(package, "metadata")
        ranges = _recorded_ranges(metadata, target, with_groups=with_groups)
        return Consumer(name, ranges, None)
    return Consumer(name, None, _metadata_url(package))


def _given_metadata(package: Table, manifest: Table) -> Table | None:
    """What the project gives in place of a package's own metadata, if so."""
    for given in tables(manifest, "dependency-metadata"):
        if _name(given) == _name(package) and _is_of_version(given, package):
            return given
    return None


def _recorded_ranges(
    metadata: Table, target: str, *, with_groups: bool
) -> tuple[SpecifierSet, ...] | None:
    """The ranges for `target` that uv.lock has of a local package.

    None when one of them cannot be read.
    """
    lines = tables(metadata, "requires-dist")
    if with_groups:
        lines += _in_groups(table(metadata, "requires-dev"))
    about = [line for line in lines if _name(line) == target]
    read = [
        (specifiers, "marker" in line)
        for line in about
        if (specifiers := read_specifiers(text(line, "specifier"))) is not None
    ]
    return _ranges_in_force(read) if len(read) == len(about) else None


def _metadata_url(package: Table) -> str | None:
    """Where an index serves the metadata of a package, next to a wheel."""
    urls = [text(wheel, "url") for wheel in tables(package, "wheels")]
    served = [f"{url}.metadata" for url in urls if url.startswith("https://")]
    return served[0] if served else None


def settle_locally(
    beyond: Sequence[SpecifierSet], consumers: Sequence[Consumer]
) -> tuple[list[SpecifierSet], list[Consumer]]:
    """What the ranges in uv.lock leave reachable, and who may still limit it.

    The consumers are those whose ranges uv.lock does not record. There are
    none when nothing is left for them to rule out.
    """
    left = list(beyond)
    for consumer in consumers:
        if consumer.ranges is not None:
            left = still_reachable(consumer.ranges, left)
    return left, [c for c in consumers if c.ranges is None] if left else []


def _mentions(override: Table, target: str) -> bool:
    """Whether an override, scoped to a package or not, sets `target`."""
    if "package" in override:
        return any(_name(d) == target for d in tables(override, "dependencies"))
    return _name(override) == target


def _is_project(package: Table) -> bool:
    """Whether a package is what is locked from the lock's own directory."""
    source = table(package, "source")
    return "." in (source.get("virtual"), source.get("editable"))


def _name(named: Table) -> str:
    """The normalised name of a package, or of what an edge leads to."""
    return canonicalize_name(text(named, "name"))
