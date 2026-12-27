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

from uv_override_prune.core import apply_fix

ORIGINAL = """[project]
name = "exp"
version = "0.1.0"

[tool.uv]
# Kept with the entries.
override-dependencies = ["urllib3>=2.1", "idna>=3"]
"""
PRUNED = ORIGINAL.replace(', "idna>=3"', "")
MODE = 0o640


def half_written(path: Path, data: str, *_: object, **__: object) -> None:
    with path.open("w") as file:
        file.write(data[: len(data) // 2])
    raise OSError(errno.ENOSPC, "No space left on device")


UNREADABLE = Failure(OSError(errno.EIO, "Input/output error"))
NO_SPACE = Failure(OSError(errno.ENOSPC, "No space left on device"))
PATCHES = [
    Patch(Path.read_text, failures=[UNREADABLE]),
    Patch(tempfile.mkstemp, failures=[NO_SPACE]),
    Patch(
        Path.write_text,
        failures=[
            NO_SPACE,
            Failure(half_written, label="half written, then no space left"),
        ],
    ),
    Patch(shutil.copymode, failures=[NO_SPACE]),
    Patch(Path.replace, failures=[NO_SPACE]),
    Patch(Path.unlink, failures=[NO_SPACE]),
]


def test_a_failed_fix_leaves_pyproject_whole():
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "pyproject.toml"

        def write_original() -> None:
            for leftover in Path(directory).iterdir():
                leftover.unlink()
            path.write_text(ORIGINAL)
            path.chmod(MODE)

        def fix() -> OSError | None:
            try:
                apply_fix(path, {"override-dependencies": ["idna>=3"]})
            except OSError as error:
                return error
            return None

        runs = run(fix, PATCHES, reset=[write_original])
        happy = next(runs)
        assert happy.return_value is None
        assert path.read_text() == PRUNED
        assert stat.S_IMODE(path.stat().st_mode) == MODE

        def the_fix_raises_what_failed(result: Result[OSError | None]):
            error = result.return_value
            assert error is not None and error.errno in (errno.EIO, errno.ENOSPC)

        def pyproject_is_as_it_was(result: Result[OSError | None]):
            assert path.read_text() == ORIGINAL

        def pyproject_keeps_its_permissions(result: Result[OSError | None]):
            assert stat.S_IMODE(path.stat().st_mode) == MODE

        def nothing_else_is_left_unless_removing_the_leftover_failed(
            result: Result[OSError | None],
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
