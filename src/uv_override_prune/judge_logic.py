"""The verdict of an entry by what `uv lock` resolves without it.

Whether an upper bound still has a use may take metadata that is to be
downloaded. A verdict that waits for some is an `Open`: `next_url` tells what
to download, and `with_metadata` goes on with the answer.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace

from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import Version

from .analyze_logic import Result, classify, find_resolved_versions, join_versions
from .bounds_logic import (
    Consumer,
    find_consumers,
    ranges_beyond,
    ranges_in_metadata,
    settle_locally,
    still_reachable,
)
from .lock_logic import Table
from .parse_logic import read_toml
from .scope_logic import Scope, depends, judge_unused, missing_extras


@dataclass(frozen=True)
class Open:
    """An entry to prune, unless it rules out what could be reached later."""

    verdict: Result  # What it is when nothing it rules out can be reached.
    target: str  # The package it is about, by its normalised name.
    resolved: tuple[Version, ...]
    # What it rules out above those, as far as the ranges read reach it.
    beyond: tuple[SpecifierSet, ...]
    # The packages that may limit the target further, from the one to read next.
    unread: tuple[Consumer, ...]
    # Those whose metadata could not be downloaded, and those that have none.
    failed: tuple[str, ...] = ()
    unavailable: tuple[str, ...] = ()


def not_evaluated(error: Exception) -> Result:
    """The verdict of an entry whose project could not be copied and read."""
    reason = error.strerror if isinstance(error, OSError) else None
    return Result("error", f"(temporary copy failed: {reason or error})")


def read_resolution(lock_text: str | None) -> Table | Result:
    """What `uv lock` resolved, or the verdict of an entry when it did not.

    None is for a `uv lock` that failed.
    """
    if lock_text is None:
        return Result("error", "lock failed")
    doc = read_toml(lock_text)
    return not_evaluated(doc) if isinstance(doc, ValueError) else doc


def judge_requirement(
    req: Requirement, lock_doc: Table, installed: Table
) -> Result | Open:
    """Judge a requirement by `lock_doc`, the resolution without it.

    `installed` is what the project locks now.
    """
    resolved = find_resolved_versions(lock_doc, req.name)
    before = find_resolved_versions(installed, req.name)
    verdict = classify(req, resolved, before, missing_extras(req, lock_doc))
    if verdict.status != "prune" or not resolved:
        return verdict
    beyond = ranges_beyond(req.specifier, resolved)
    # uv.lock has the declared ranges only for local packages, so the rest are
    # read from the index, and only when the local ones don't settle it.
    consumers = find_consumers(lock_doc, req.name) if beyond else []
    left, unread = settle_locally(beyond, consumers)
    return _settled(
        Open(
            verdict=verdict,
            target=canonicalize_name(req.name),
            resolved=tuple(resolved),
            beyond=tuple(left),
            unread=tuple(unread),
        )
    )


def judge_scope(
    scope: Scope, lock_doc: Table, installed: Table
) -> Result | list[tuple[str, Result | Open]]:
    """Judge a scoped override by `lock_doc`, the resolution without it.

    Its verdict when it is not in force. Otherwise those of its requirements,
    each with the name of its package, for `scope_logic.combine` once none is open.
    """
    unused = judge_unused(scope, lock_doc, installed)
    if unused is not None:
        return unused
    return [
        (
            req.name,
            judge_requirement(req, lock_doc, installed)
            if depends(scope, lock_doc, req.name)
            else Result("keep", f"(added to {scope.package})"),
        )
        for req in scope.requirements
    ]


def next_url(judged: Open) -> str | None:
    """Where the metadata to read next is served; None when it is not."""
    return judged.unread[0].metadata_url if judged.unread else None


def with_metadata(judged: Open, answer: bytes | Exception | None) -> Result | Open:
    """Go on with what the download of the metadata at `next_url` gave.

    None is for metadata that is not served.
    """
    if not judged.unread:
        return _settled(judged)
    consumer, *unread = judged.unread
    rest = replace(judged, unread=tuple(unread))
    if isinstance(answer, Exception):
        return _settled(replace(rest, failed=(*rest.failed, consumer.name)))
    ranges = None if answer is None else ranges_in_metadata(answer, judged.target)
    if ranges is None:
        return _settled(replace(rest, unavailable=(*rest.unavailable, consumer.name)))
    return _settled(replace(rest, beyond=tuple(still_reachable(ranges, rest.beyond))))


def _settled(judged: Open) -> Result | Open:
    """The verdict once nothing that is still to be read could change it."""
    if judged.beyond and judged.unread:
        return judged
    against = judge_upper_bound(
        judged.resolved, judged.beyond, judged.failed, judged.unavailable
    )
    return against or judged.verdict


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
