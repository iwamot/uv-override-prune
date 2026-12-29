"""Changes to the text of a pyproject.toml, using tomlkit.

Each takes the text and returns it changed. Comments and formatting on
untouched lines are preserved.
"""

import glob
import re
from collections.abc import Callable, MutableMapping
from pathlib import Path
from typing import cast

import tomlkit
from packaging.requirements import Requirement
from tomlkit import TOMLDocument
from tomlkit.items import Array, InlineTable, Item, Table

from .analyze_logic import is_same_requirement, is_scoped


def get_uv_array(doc: TOMLDocument, section_key: str) -> Array:
    """Return the `[tool.uv].<section_key>` array from `doc`."""
    tool = cast(Table, doc["tool"])
    uv = cast(Table, tool["uv"])
    return cast(Array, uv[section_key])


def entry_text(item: Item) -> str:
    """The text an entry is shown and matched by.

    A string entry is its requirement. A scoped override is a table, so
    it is kept as written in pyproject.toml. Either may span lines, and is
    the same text whichever line endings the file has.
    """
    text = item.as_string() if isinstance(item, InlineTable) else str(item)
    return text.replace("\r\n", "\n")


def rewrite_paths(text: str, original_dir: Path) -> str:
    """Rewrite relative paths to absolutes anchored at `original_dir`.

    Covers what `uv lock` reads: [tool.uv.sources] path deps,
    [tool.uv.workspace] members and exclude, local indexes and find-links,
    [project] readme. Build-backend-specific references (setuptools
    packages.find, hatch build config, etc.) are not rewritten and may
    still cause `uv lock` to fail for projects with [build-system].
    """
    doc = tomlkit.parse(text)
    for held, key in _paths(doc):
        held[key] = _absolute(str(held[key]), original_dir)
    # The directory is a path and not a pattern, so what a glob would read in
    # its name is escaped.
    pattern_dir = Path(glob.escape(str(original_dir)))
    for held, key in _patterns(doc):
        held[key] = _absolute(str(held[key]), pattern_dir)
    for held, key in _index_locations(doc):
        location = str(held[key])
        if not _URL.match(location):
            held[key] = _absolute(location, original_dir)
    return tomlkit.dumps(doc)


# Longer than one letter, which is a drive of Windows.
_URL = re.compile(r"[A-Za-z][A-Za-z0-9+.-]+:")

# What holds a value, and where in it the value is.
type _Place = tuple[MutableMapping[object, object], object]


def _paths(doc: TOMLDocument) -> list[_Place]:
    """Where the document has a path."""
    project = _get_table(doc, "project") or {}
    sources = _get_table(doc, "tool", "uv", "sources") or {}
    return [
        *_texts(project, "readme"),
        *_texts(project.get("readme"), "file"),
        # A source is a table, or a list of them with a marker each.
        *(
            place
            for source in sources.values()
            for each in (source if isinstance(source, list) else [source])
            for place in _texts(each, "path")
        ),
    ]


def _patterns(doc: TOMLDocument) -> list[_Place]:
    """Where the document has a glob pattern of paths."""
    workspace = _get_table(doc, "tool", "uv", "workspace") or {}
    return [*_texts(workspace, "members"), *_texts(workspace, "exclude")]


def _index_locations(doc: TOMLDocument) -> list[_Place]:
    """Where the document has the location of an index, a URL or a path."""
    uv = _get_table(doc, "tool", "uv") or {}
    indexes = uv.get("index", [])
    return [
        *(place for index in indexes for place in _texts(index, "url")),
        *_texts(uv, "index-url"),
        *_texts(uv, "extra-index-url"),
        *_texts(uv, "find-links"),
    ]


def _texts(held: object, key: str) -> list[_Place]:
    """Where `held` has text under `key`: there, or in each item of a list.
    Nowhere when it is no table or has neither; uv is left to refuse that."""
    if not isinstance(held, MutableMapping):
        return []
    value = held.get(key)
    if isinstance(value, str):
        return [(held, key)]
    if isinstance(value, list):
        items = cast(MutableMapping[object, object], value)
        return [(items, i) for i, each in enumerate(value) if isinstance(each, str)]
    return []


PLACEHOLDER_VERSION = "0.0.0"

# `[project]` fields that take part in resolution. When one of these is
# dynamic, uv must build the project to learn its value, and the temp
# copy has no sources to build from. Some backends then build anyway with
# the field empty (setuptools does when a `file =` source is missing),
# which would make every entry look unused.
BUILD_ONLY_FIELDS = ("dependencies", "optional-dependencies", "requires-python")


def dynamic_build_fields(doc: TOMLDocument) -> list[str]:
    """The `[project] dynamic` fields that uv can only read by building.

    Empty when the copy can be locked from static metadata alone.
    """
    project = _get_table(doc, "project")
    if project is None or "dynamic" not in project:
        return []
    dynamic = [str(f) for f in cast(Array, project["dynamic"])]
    return [f for f in BUILD_ONLY_FIELDS if f in dynamic]


def pin_dynamic_version(text: str) -> str:
    """Replace a dynamic `[project] version` with a static placeholder.

    A dynamic version would make uv build the project like the fields in
    `BUILD_ONLY_FIELDS`, but unlike them it takes no part in resolving
    the dependencies, so any value will do.
    """
    doc = tomlkit.parse(text)
    project = _get_table(doc, "project")
    if project is None or "dynamic" not in project:
        return text
    dynamic = cast(Array, project["dynamic"])
    if "version" not in dynamic:
        return text
    dynamic.remove("version")
    if not dynamic:
        del project["dynamic"]
    project["version"] = PLACEHOLDER_VERSION
    return tomlkit.dumps(doc)


def _get_table(
    parent: MutableMapping[str, object],
    *keys: str,
) -> Table | None:
    """Walk into nested tomlkit tables; return None if any key is missing."""
    current: MutableMapping[str, object] = parent
    for key in keys:
        if key not in current:
            return None
        next_val = current[key]
        if not isinstance(next_val, MutableMapping):
            return None
        current = cast(MutableMapping[str, object], next_val)
    return cast(Table, current)


def _absolute(path: str, original_dir: Path) -> str:
    """The path anchored at `original_dir`, or as it is when it is absolute."""
    if Path(path).is_absolute():
        return path
    # Any `..` is left for uv to follow, as it does in the original.
    return str(original_dir / path)


def remove_entries(text: str, by_section: dict[str, list[str]]) -> str:
    """Remove the given entries from the override/constraint arrays.

    A BOM at the start of the text stays there.
    """
    toml = text.removeprefix("\ufeff")
    bom = text[: len(text) - len(toml)]
    doc = tomlkit.parse(toml)
    for section_key, entries in by_section.items():
        arr = get_uv_array(doc, section_key)
        for entry in entries:
            del arr[[entry_text(item) for item in arr].index(entry)]
    return bom + tomlkit.dumps(doc)


def _is_text(entry: str) -> Callable[[str], bool]:
    return lambda text: text == entry


def _is_requirement(req: Requirement) -> Callable[[str], bool]:
    return lambda text: is_same_requirement(text, req)


def prepare_modified_text(
    original_text: str,
    section_key: str,
    entry: str,
    original_dir: Path,
) -> str:
    """Produce pyproject.toml text that `uv lock` can use without `entry`.

    Every element equal to `entry` as a Requirement is removed, or as text
    for a scoped override, not just the first: a duplicated entry must leave no copy behind, or the
    remaining copy would keep the bound in force and the natural
    resolution would look as if the entry were redundant.

    Relative paths are absolutised and a dynamic version is pinned so
    that the copy locks in a directory that holds nothing else.
    """
    doc = tomlkit.parse(original_text)
    arr = get_uv_array(doc, section_key)
    same = _is_text(entry) if is_scoped(entry) else _is_requirement(Requirement(entry))
    for index in reversed(range(len(arr))):
        if same(entry_text(arr[index])):
            del arr[index]
    return pin_dynamic_version(rewrite_paths(tomlkit.dumps(doc), original_dir))
