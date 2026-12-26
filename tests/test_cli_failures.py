"""How the command ends when it cannot read or write the project's files,
or cannot make out what it read.

Exit code 1 says that prunable entries were found, and it is also what Python
ends with after a traceback. Whatever fails, the command must say so on stderr
and end with 2 instead.
"""

import errno
import shutil
import sys
import tempfile
from pathlib import Path

import pytest
from footfault import Boundary, Case, cases, check, raises

from uv_override_prune.cli import main

# The second entry repeats the first, so it is prunable without running uv.
PROJECT = """[tool.uv]
override-dependencies = [
    "idna>=3; python_version >= '3'",
    "idna>=3; python_version >= '3'",
]
"""


def no_space() -> OSError:
    return OSError(errno.ENOSPC, "No space left on device")


ANY_CALL = [raises(no_space)]


def test_a_failed_read_or_fix_is_told_and_ends_with_2(tmp_path, monkeypatch, capsys):
    path = tmp_path / "pyproject.toml"
    monkeypatch.setattr(sys, "argv", ["uv-override-prune", str(path), "--fix"])

    def run() -> tuple[int, str]:
        return main(), capsys.readouterr().err

    def before() -> None:
        path.write_text(PROJECT)
        (tmp_path / "uv.lock").write_text("version = 1\n")

    happy, *failed = cases(
        run,
        [
            Boundary(Path, "read_text", failures=ANY_CALL),
            Boundary(tempfile, "mkstemp", failures=ANY_CALL),
            Boundary(Path, "write_text", failures=ANY_CALL),
            Boundary(shutil, "copymode", failures=ANY_CALL),
            Boundary(Path, "replace", failures=ANY_CALL),
        ],
        before=before,
    )

    assert happy.result == (0, "")

    def the_command_ends_with_2(case: Case[tuple[int, str]]):
        code, _ = case.result
        assert code == 2

    def the_failure_is_told_on_stderr(case: Case[tuple[int, str]]):
        _, told = case.result
        assert told.startswith("error: ")
        assert "No space left on device" in told

    check(failed, the_command_ends_with_2, the_failure_is_told_on_stderr)


@pytest.mark.parametrize("name", ["pyproject.toml", "uv.lock"])
def test_a_file_that_is_not_utf8_is_told_and_ends_with_2(
    name, tmp_path, monkeypatch, capsys
):
    (tmp_path / "pyproject.toml").write_text(PROJECT)
    (tmp_path / name).write_bytes(b"\xff")
    monkeypatch.setattr(
        sys, "argv", ["uv-override-prune", str(tmp_path / "pyproject.toml")]
    )

    assert main() == 2
    assert capsys.readouterr().err.startswith("error: ")


@pytest.mark.parametrize(
    "text",
    [
        "[tool.uv\n",
        "[tool.uv]\noverride-dependencies = [\n",
        "[tool.uv]\noverride-dependencies = []\noverride-dependencies = []\n",
        "[tool.uv]\n[tool.uv]\n",
        "tool.uv.x = 1\n[tool.uv]\n",
    ],
    ids=[
        "a table left open",
        "a list left open",
        "a key given twice",
        "a table given twice",
        "a table given again after its key",
    ],
)
def test_a_pyproject_that_is_not_toml_is_told_and_ends_with_2(
    text, tmp_path, monkeypatch, capsys
):
    path = tmp_path / "pyproject.toml"
    path.write_text(text)
    monkeypatch.setattr(sys, "argv", ["uv-override-prune", str(path), "--fix"])

    assert main() == 2
    told = capsys.readouterr()
    assert told.err.startswith("error: malformed pyproject.toml: ")
    assert " at line " in told.err
    assert told.out == ""
    assert path.read_text() == text
