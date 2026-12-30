"""Readings of text that say it is not valid, rather than raise."""

from __future__ import annotations

import tomlkit
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.version import Version
from tomlkit import TOMLDocument
from tomlkit.exceptions import TOMLKitError

# Python turns no more than 4300 digits into a number or back. In a text that
# is shorter, that holds for each number and for the one after it.
_LONGEST_VERSION = 4299


def read_toml(text: str) -> TOMLDocument | ValueError:
    """The document that a TOML text is, or why it is none."""
    try:
        return tomlkit.parse(text)
    except ValueError as e:
        return e
    except TOMLKitError as e:
        return ValueError(str(e))


def read_version(text: object) -> Version | None:
    """The version that a text is, or None when it is none."""
    if not isinstance(text, str) or len(text) > _LONGEST_VERSION:
        return None
    try:
        return Version(text)
    except ValueError:
        return None


def read_specifiers(text: str) -> SpecifierSet | None:
    """The range that a text is, or None when it is none."""
    try:
        specifiers = SpecifierSet(text)
    except ValueError:
        return None
    return specifiers if _is_ordered(specifiers) else None


def read_requirement(text: str) -> Requirement | None:
    """The requirement that a text is, or None when it is none."""
    try:
        req = Requirement(text)
    except ValueError:
        return None
    return req if _is_ordered(req.specifier) else None


def _is_ordered(specifiers: SpecifierSet) -> bool:
    """Whether every version that is to be compared by its order can be.

    `===` compares text, which need not be a version.
    """
    return all(
        read_version(spec.version.removesuffix(".*")) is not None
        for spec in specifiers
        if spec.operator != "==="
    )
