"""What `apply_fix` leaves when a file operation fails.

Each run fails one of the calls the fix makes to the file system, at every
position and in every way its patch lists, and once more each call the
failure brings about. Writing can stop partway, as when the disk fills up.
Whatever fails, pyproject.toml is as it was, keeps its permissions, and
nothing else is left beside it unless removing the leftover failed too;
the fix raises exactly when a call failed.
"""

import errno
import shutil
import stat
import tempfile
from pathlib import Path

from footfault import Failure, Patch, Result, check, run

from uv_override_prune.audit_service import apply_fix

ORIGINAL = """\ufeff[project]
name = "exp"
version = "0.1.0"

[tool.uv]
# Kept with the entries.
override-dependencies = [
    "urllib3>=2.1", # needed
    "idna>=3",
    { package = { name = "httpx" }, dependencies = ["idna>=3"] },
]
constraint-dependencies = ["idna>=3", "certifi>=2", "anyio>=4", "certifi>=2"]
""".replace("\n", "\r\n")
PRUNABLE = {
    "override-dependencies": ["idna>=3"],
    "constraint-dependencies": ["certifi>=2", "anyio>=4"],
}
# One copy goes for each time an entry is given.
PRUNED = ORIGINAL.replace('    "idna>=3",\r\n', "").replace(
    ', "certifi>=2", "anyio>=4"', ""
)
MODE = 0o640

UNREADABLE = OSError(errno.EIO, "Input/output error")
NO_SPACE = OSError(errno.ENOSPC, "No space left on device")
# Not an `Exception`, as when a signal ends the program.
STOPPED = SystemExit(143)


def half_written(path: Path, data: bytes) -> None:
    with path.open("wb") as file:
        file.write(data[: len(data) // 2])
    raise NO_SPACE


PATCHES = [
    Patch(Path.read_bytes, failures=[Failure(UNREADABLE)]),
    Patch(tempfile.mkstemp, failures=[Failure(NO_SPACE)]),
    Patch(
        Path.write_bytes,
        failures=[
            Failure(NO_SPACE),
            Failure(STOPPED),
            Failure(half_written, label="half written, then no space left"),
        ],
    ),
    Patch(shutil.copymode, failures=[Failure(NO_SPACE)]),
    Patch(Path.replace, failures=[Failure(NO_SPACE)]),
    Patch(Path.unlink, failures=[Failure(NO_SPACE)]),
]


def test_a_failed_fix_leaves_pyproject_whole():
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "pyproject.toml"

        def write_original() -> None:
            for leftover in Path(directory).iterdir():
                leftover.unlink()
            path.write_bytes(ORIGINAL.encode())
            path.chmod(MODE)

        runs = run(
            apply_fix,
            args=[path, PRUNABLE],
            patches=PATCHES,
            reset=[write_original],
        )
        next(runs)
        assert path.read_bytes() == PRUNED.encode()
        assert stat.S_IMODE(path.stat().st_mode) == MODE

        def the_fix_raises_what_failed(result: Result[None]):
            assert result.raised in (UNREADABLE, NO_SPACE, STOPPED)

        def pyproject_is_as_it_was(result: Result[None]):
            assert path.read_bytes() == ORIGINAL.encode()

        def pyproject_keeps_its_permissions(result: Result[None]):
            assert stat.S_IMODE(path.stat().st_mode) == MODE

        def nothing_else_is_left_unless_removing_the_leftover_failed(
            result: Result[None],
        ):
            if not result.failed_calls(to=Path.unlink):
                assert [p.name for p in Path(directory).iterdir()] == [path.name]

        check(
            runs,
            the_fix_raises_what_failed,
            pyproject_is_as_it_was,
            pyproject_keeps_its_permissions,
            nothing_else_is_left_unless_removing_the_leftover_failed,
        )
