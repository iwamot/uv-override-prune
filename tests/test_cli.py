"""What the command prints and ends with, as the README says.

A repeated entry is prunable and one with a marker is skipped, both without
running uv, so no project is locked here.
"""

import shutil
import sys
import tomllib
from pathlib import Path

import pytest

from uv_override_prune.cli import main

TWICE = "idna>=3; python_version >= '3'"
SKIPPED = "certifi>=2; python_version >= '3'"


def project(*entries: str) -> str:
    listed = "".join(f'    "{entry}",\n' for entry in entries)
    return f"[tool.uv]\noverride-dependencies = [\n{listed}]\n"


def entries_in(directory: Path) -> list[str]:
    data = tomllib.loads((directory / "pyproject.toml").read_text())
    return data["tool"]["uv"]["override-dependencies"]


def command(
    monkeypatch: pytest.MonkeyPatch, directory: Path, text: str | None, *args: str
) -> int:
    """Run the command in a directory, on this pyproject.toml if there is one."""
    if text is not None:
        (directory / "pyproject.toml").write_text(text)
        (directory / "uv.lock").write_text("version = 1\n")
    monkeypatch.chdir(directory)
    monkeypatch.setattr(sys, "argv", ["uv-override-prune", *args])
    return main()


def test_prunable_entries_are_listed_and_end_with_1(tmp_path, monkeypatch, capsys):
    text = project(TWICE, SKIPPED, TWICE)

    assert command(monkeypatch, tmp_path, text) == 1

    told = capsys.readouterr()
    lines = told.out.splitlines()
    assert lines[0] == "=== override-dependencies (3 entries) ==="
    assert [line.split()[0] for line in lines[1:4]] == ["[SKIP]", "[SKIP]", "[PRUNE]"]
    # The labels are of one width, so the entries line up.
    assert (
        len({len(line) - len(line.split(" ", 1)[1].lstrip()) for line in lines[1:4]})
        == 1
    )
    assert "--fix" in lines[-1]
    assert told.err == ""
    assert (tmp_path / "pyproject.toml").read_text() == text


def test_fix_prunes_the_entries_and_ends_with_0(tmp_path, monkeypatch, capsys):
    text = project(TWICE, SKIPPED, TWICE)

    assert command(monkeypatch, tmp_path, text, "--fix") == 0

    assert "Pruned 1 entry from ./pyproject.toml." in capsys.readouterr().out
    assert sorted(entries_in(tmp_path)) == sorted([TWICE, SKIPPED])


@pytest.mark.parametrize("args", [[], ["--fix"]])
def test_nothing_prunable_ends_with_0(args, tmp_path, monkeypatch, capsys):
    text = project(SKIPPED)

    assert command(monkeypatch, tmp_path, text, *args) == 0

    assert "No prunable entries found." in capsys.readouterr().out
    assert (tmp_path / "pyproject.toml").read_text() == text


def test_a_project_that_is_not_there_is_told_and_ends_with_2(
    tmp_path, monkeypatch, capsys
):
    assert command(monkeypatch, tmp_path, None) == 2
    assert "File not found: ./pyproject.toml" in capsys.readouterr().err

    assert command(monkeypatch, tmp_path, None, "elsewhere/pyproject.toml") == 2
    assert "File not found: elsewhere/pyproject.toml" in capsys.readouterr().err


def test_without_uv_entries_are_not_audited(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(shutil, "which", lambda _: None)

    assert command(monkeypatch, tmp_path, project(TWICE, TWICE)) == 2
    assert "uv not found on PATH" in capsys.readouterr().err
    # With nothing to audit, uv is not needed.
    assert command(monkeypatch, tmp_path, project()) == 0


def test_a_project_without_a_lockfile_is_told_it_is_resolved_afresh(
    tmp_path, monkeypatch, capsys
):
    (tmp_path / "pyproject.toml").write_text(project(TWICE))

    assert command(monkeypatch, tmp_path, None) == 0
    assert "uv.lock not found" in capsys.readouterr().err


def test_an_entry_that_cannot_be_read_ends_with_2_even_when_others_are_pruned(
    tmp_path, monkeypatch, capsys
):
    text = project(TWICE, "not a requirement", TWICE)

    assert command(monkeypatch, tmp_path, text, "--fix") == 2

    out = capsys.readouterr().out
    assert "[ERROR] not a requirement" in out
    assert "1 entry could not be evaluated." in out
    assert sorted(entries_in(tmp_path)) == sorted([TWICE, "not a requirement"])
