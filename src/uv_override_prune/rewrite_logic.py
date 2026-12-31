"""Changes to the text of a pyproject.toml, using tomlkit.

Each takes the text and returns it changed. Comments and formatting on
untouched lines are preserved.
"""

import glob
import os.path
import re
from collections.abc import Mapping, MutableMapping, Sequence
from pathlib import Path
from typing import cast

import tomlkit
from tomlkit import TOMLDocument
from tomlkit.items import AoT, Array, InlineTable, Item, Table

from .analyze_logic import is_same_requirement, is_scoped
from .parse_logic import read_requirement, read_toml


def find_uv_array(
    doc: TOMLDocument, section_key: str
) -> Array | AoT | ValueError | None:
    """The `[tool.uv].<section_key>` array of `doc`, None when it has none.

    An error when something else is in its place, which uv refuses too.
    """
    uv = _get_table(doc, "tool", "uv")
    if uv is None or section_key not in uv:
        return None
    value = uv[section_key]
    if isinstance(value, Array | AoT):
        return value
    return ValueError(f"[tool.uv] {section_key} is not a list")


def entry_text(item: Item) -> str:
    """The text an entry is shown and matched by.

    A string entry is its requirement. A scoped override is a table, so
    it is kept as written in pyproject.toml. Either may span lines, and is
    the same text whichever line endings the file has.
    """
    text = item.as_string() if isinstance(item, InlineTable) else _shown(item)
    return text.replace("\r\n", "\n")


def _shown(item: Item) -> str:
    """The value of an item as text, or as written when Python shows none."""
    try:
        return str(item)
    except ValueError:  # A number of more digits than it turns into text.
        return item.as_string()


def rewrite_paths(text: str, original_dir: Path) -> str | ValueError:
    """Rewrite relative paths to absolutes anchored at `original_dir`.

    Covers what `uv lock` reads: [tool.uv.sources] path deps and
    workspaces, [tool.uv.workspace] members and exclude, local indexes and
    find-links, [project] readme. Build-backend-specific references
    (setuptools packages.find, hatch build config, etc.) are not rewritten
    and may still cause `uv lock` to fail for projects with [build-system].
    A source or a member that is the project itself is the copy, since the
    one in `original_dir` would be a second project of the same name.
    Why the text cannot be read when it is no TOML.
    """
    doc = read_toml(text)
    if isinstance(doc, ValueError):
        return doc
    for held, key in _paths(doc):
        held[key] = _from_copy(str(held[key]), original_dir)
    # The directory is a path and not a pattern, so what a glob would read in
    # its name is escaped.
    pattern_dir = Path(glob.escape(str(original_dir)))
    for held, key in _patterns(doc):
        held[key] = _from_copy(str(held[key]), pattern_dir)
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
            for key in ("path", "workspace")
            for place in _texts(each, key)
        ),
    ]


def _patterns(doc: TOMLDocument) -> list[_Place]:
    """Where the document has a glob pattern of paths."""
    workspace = _get_table(doc, "tool", "uv", "workspace") or {}
    return [*_texts(workspace, "members"), *_texts(workspace, "exclude")]


def _index_locations(doc: TOMLDocument) -> list[_Place]:
    """Where the document has the location of an index, a URL or a path."""
    uv = _get_table(doc, "tool", "uv") or {}
    indexes = uv.get("index")
    listed = indexes if isinstance(indexes, list) else []
    return [
        *(place for index in listed for place in _texts(index, "url")),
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
    project = _get_table(doc, "project") or {}
    dynamic = project.get("dynamic")
    if not isinstance(dynamic, list):
        return []
    return [f for f in BUILD_ONLY_FIELDS if f in dynamic]


def pin_dynamic_version(text: str) -> str | ValueError:
    """Replace a dynamic `[project] version` with a static placeholder.

    A dynamic version would make uv build the project like the fields in
    `BUILD_ONLY_FIELDS`, but unlike them it takes no part in resolving
    the dependencies, so any value will do.
    Why the text cannot be read when it is no TOML.
    """
    doc = read_toml(text)
    if isinstance(doc, ValueError):
        return doc
    project = _get_table(doc, "project")
    dynamic = None if project is None else project.get("dynamic")
    if project is None or not isinstance(dynamic, list) or "version" not in dynamic:
        return text
    for index in reversed(range(len(dynamic))):
        if dynamic[index] == "version":
            del dynamic[index]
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


def _from_copy(path: str, original_dir: Path) -> str:
    """The path as a copy of the project has it: "." for the project itself,
    and anchored at `original_dir` for anything else."""
    absolute = _absolute(path, original_dir)
    itself = os.path.normpath(absolute) == os.path.normpath(original_dir)
    return "." if itself else absolute


def remove_entries(
    text: str, by_section: Mapping[str, Sequence[str]]
) -> str | ValueError:
    """Remove the given entries from the override/constraint arrays.

    A BOM at the start of the text stays there. An error when the text is no
    TOML, or has not all of the entries.
    """
    toml = text.removeprefix("\ufeff")
    bom = text[: len(text) - len(toml)]
    doc = read_toml(toml)
    if isinstance(doc, ValueError):
        return doc
    for section_key, entries in by_section.items():
        arr = find_uv_array(doc, section_key)
        if isinstance(arr, ValueError):
            return arr
        for entry in entries:
            held = [] if arr is None else [entry_text(item) for item in arr]
            if arr is None or entry not in held:
                return ValueError(f"no entry {entry} in {section_key}")
            del arr[held.index(entry)]
    return bom + tomlkit.dumps(doc)


def _is_same_entry(text: str, entry: str) -> bool:
    """Whether `text` asks for the same as `entry`.

    A requirement is the same in any spelling, a scoped override only as text.
    """
    req = None if is_scoped(entry) else read_requirement(entry)
    return text == entry if req is None else is_same_requirement(text, req)


def prepare_modified_text(
    original_text: str,
    section_key: str,
    entry: str,
    original_dir: Path,
) -> str | ValueError:
    """Produce pyproject.toml text that `uv lock` can use without `entry`.

    Relative paths are absolutised and a dynamic version is pinned so
    that the copy locks in a directory that holds nothing else.
    Why the text cannot be read when it is no TOML, or has no list where
    the entry belongs.
    """
    anchored = rewrite_paths(original_text, original_dir)
    if isinstance(anchored, ValueError):
        return anchored
    without = _without_entry(anchored, section_key, entry)
    if isinstance(without, ValueError):
        return without
    return pin_dynamic_version(without)


def _without_entry(text: str, section_key: str, entry: str) -> str | ValueError:
    """Remove every element of a section that is the same as `entry`.

    Not just the first: a duplicated entry must leave no copy behind, or
    the remaining copy would keep the bound in force and the natural
    resolution would look as if the entry were redundant.
    """
    doc = read_toml(text)
    if isinstance(doc, ValueError):
        return doc
    arr = find_uv_array(doc, section_key)
    if isinstance(arr, ValueError):
        return arr
    if arr is not None:
        for index in reversed(range(len(arr))):
            if _is_same_entry(entry_text(arr[index]), entry):
                del arr[index]
    return tomlkit.dumps(doc)
