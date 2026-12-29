"""What the command prints and ends with, also when it cannot read or write
the project's files, cannot make out what it read, or cannot print.

Exit code 1 says that prunable entries were found, and it is also what Python
ends with after a traceback. Whatever fails, the command must say so on stderr
and end with 2 instead.

A repeated entry is prunable and one with a marker is skipped, both without
running uv, so no project is locked here.
"""

import errno
import shutil
import sys
import tempfile
from io import StringIO
from pathlib import Path

import pytest
from footfault import Failure, Patch, Result, check, run

from uv_override_prune.cli import main

TWICE = "idna>=3; python_version >= '3'"
SKIPPED = "certifi>=2; python_version >= '3'"
UNREAD = "not a requirement"


def project(*entries: str) -> str:
    listed = "".join(f'    "{entry}",\n' for entry in entries)
    return f"[tool.uv]\noverride-dependencies = [\n{listed}]\n"


def is_pyproject(path: Path, *_: object, **__: object) -> bool:
    return path.name == "pyproject.toml"


# Each failure is given with what tells it on stderr.
UNREADABLE = Failure(OSError(errno.EIO, "Input/output error"))
NOT_UTF8 = Failure(UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"))
NOT_TOML = {
    Failure(text, label=label, when=is_pyproject): "error: malformed pyproject.toml: "
    for label, text in {
        "a table left open": "[tool.uv\n",
        "a list left open": "[tool.uv]\noverride-dependencies = [\n",
        "a key given twice": (
            "[tool.uv]\noverride-dependencies = []\noverride-dependencies = []\n"
        ),
        "a table given twice": "[tool.uv]\n[tool.uv]\n",
        "a table given again after its key": "tool.uv.x = 1\n[tool.uv]\n",
    }.items()
}
NO_SPACE = Failure(OSError(errno.ENOSPC, "No space left on device"))
NO_FILE = Failure(False, label="no such file")
# What Python 3.12 raises for a file in a directory that is closed to the user.
CLOSED = Failure(PermissionError(errno.EACCES, "Permission denied"))
NOT_PRINTED = Failure(BrokenPipeError(errno.EPIPE, "Broken pipe"))
NO_UV = Failure(None, label="uv not found")
TOLD = {
    UNREADABLE: "Input/output error",
    NOT_UTF8: "invalid start byte",
    **NOT_TOML,
    NO_SPACE: "No space left on device",
    NO_FILE: "File not found: ",
    CLOSED: "Permission denied",
    NOT_PRINTED: "Broken pipe",
    NO_UV: "uv not found on PATH",
}


class Output(StringIO):
    """A standard output that tells whether it was closed, and can still be
    read then."""

    ended = False

    def close(self) -> None:
        self.ended = True


NO_ENTRIES = """\
=== override-dependencies (0 entries) ===

No prunable entries found.
"""
FOUND = f"""\
=== override-dependencies (3 entries) ===
[SKIP]  {TWICE}     (has-marker)
[SKIP]  {SKIPPED}  (has-marker)
[PRUNE] {TWICE}     (duplicate)

"""
NOTHING = f"""\
=== override-dependencies (1 entry) ===
[SKIP]  {SKIPPED}  (has-marker)

No prunable entries found.
"""
IN_PART = f"""\
=== override-dependencies (3 entries) ===
[SKIP]  {TWICE}  (has-marker)
[ERROR] {UNREAD}               parse error
[PRUNE] {TWICE}  (duplicate)

Pruned 1 entry from PATH.
1 entry could not be evaluated.
"""


# Each row is the entries of a project, whether they are to be pruned, and
# then the exit code, what is printed with PATH for the file, and the entries
# that are left, all when nothing fails.
@pytest.mark.parametrize(
    ("entries", "fixing", "ending", "printed", "left"),
    [
        (
            [TWICE, SKIPPED, TWICE],
            False,
            1,
            f"{FOUND}Run with --fix to prune entries marked [PRUNE].\n",
            [TWICE, SKIPPED, TWICE],
        ),
        (
            [TWICE, SKIPPED, TWICE],
            True,
            0,
            f"{FOUND}Pruned 1 entry from PATH.\n",
            [SKIPPED, TWICE],
        ),
        ([], False, 0, NO_ENTRIES, []),
        ([SKIPPED], False, 0, NOTHING, [SKIPPED]),
        ([SKIPPED], True, 0, NOTHING, [SKIPPED]),
        # What could not be evaluated outranks what was pruned.
        ([TWICE, UNREAD, TWICE], True, 2, IN_PART, [UNREAD, TWICE]),
    ],
)
# The file given to the command, and whether a lockfile is next to it.
@pytest.mark.parametrize(
    ("given", "locked"), [(None, True), ("demo/pyproject.toml", False)]
)
def test_the_command_tells_what_it_found_or_what_failed(
    entries, fixing, ending, printed, left, given, locked, tmp_path, monkeypatch
):
    shown = given or "./pyproject.toml"
    path = tmp_path / shown
    path.parent.mkdir(exist_ok=True)
    args = [*([given] if given else []), *(["--fix"] if fixing else [])]
    out, err = Output(), StringIO()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["uv-override-prune", *args])
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)

    def start_afresh() -> None:
        path.write_text(project(*entries))
        if locked:
            path.with_name("uv.lock").write_text("version = 1\n")
        out.ended = False
        for stream in (out, err):
            stream.seek(0)
            stream.truncate()

    runs = run(
        main,
        [
            Patch(Path.exists, failures=[NO_FILE, CLOSED]),
            Patch(shutil.which, failures=[NO_UV]),
            Patch(Path.read_text, failures=[UNREADABLE, NOT_UTF8, *NOT_TOML]),
            Patch(Path.read_bytes, failures=[UNREADABLE]),
            Patch(tempfile.mkstemp, failures=[NO_SPACE]),
            Patch(Path.write_bytes, failures=[NO_SPACE]),
            Patch(shutil.copymode, failures=[NO_SPACE]),
            Patch(Path.replace, failures=[NO_SPACE]),
            Patch(out.write, failures=[NOT_PRINTED]),
        ],
        reset=[start_afresh],
    )

    assert next(runs).return_value == ending
    assert out.getvalue() == printed.replace("PATH", shown)
    assert err.getvalue() == (
        ""
        if locked or not entries
        else "note: uv.lock not found; evaluating against a fresh resolution\n"
    )
    assert path.read_text() == project(*left)

    def the_command_ends_with_2(result: Result[int]):
        assert result.return_value == 2

    def the_failure_is_told_on_stderr(result: Result[int]):
        assert all(TOLD[failure] in err.getvalue() for failure in result.failures())
        if NO_FILE in result.failures():
            assert err.getvalue() == f"File not found: {shown}\n"

    def a_text_that_is_not_toml_is_told_with_its_line_and_audited_no_further(
        result: Result[int],
    ):
        if result.failures()[0] in NOT_TOML:
            assert " at line " in err.getvalue()
            assert out.getvalue() == ""

    def the_project_is_as_it_was_unless_only_telling_of_the_fix_failed(
        result: Result[int],
    ):
        fixed = any(not call.failure for call in result.calls(to=Path.replace))
        assert path.read_text() == project(*(left if fixed else entries))
        assert not fixed or NOT_PRINTED in result.failures()

    def nothing_is_left_to_print_as_python_ends(result: Result[int]):
        if NOT_PRINTED in result.failures():
            assert out.ended

    check(
        runs,
        the_command_ends_with_2,
        the_failure_is_told_on_stderr,
        the_project_is_as_it_was_unless_only_telling_of_the_fix_failed,
        nothing_is_left_to_print_as_python_ends,
        a_text_that_is_not_toml_is_told_with_its_line_and_audited_no_further,
    )
