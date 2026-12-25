"""What `apply_fix` leaves when a file operation fails.

Each run fails one of the calls the fix makes to the file system, at every
position and in every way its boundary lists, and once more each call the
failure brings about. Writing can stop partway, as when the disk fills up.
Whatever fails, pyproject.toml is either as it was or pruned, keeps its
permissions, and nothing else is left beside it unless removing the
leftover failed too; the fix raises exactly when a call failed.
"""

import errno
import shutil
import stat
import tempfile
from pathlib import Path

from footfault import Boundary, Case, Failure, cases, check, only_when, raises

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


def no_space() -> OSError:
    return OSError(errno.ENOSPC, "No space left on device")


def half_written(path: Path, data: str, *_: object, **__: object) -> None:
    with path.open("w") as file:
        file.write(data[: len(data) // 2])
    raise no_space()


ANY_CALL = [raises(no_space)]
BOUNDARIES = [
    Boundary(Path, "read_text", failures=ANY_CALL),
    Boundary(tempfile, "mkstemp", failures=ANY_CALL),
    Boundary(
        Path,
        "write_text",
        failures=[*ANY_CALL, Failure("half written, then no space left", half_written)],
    ),
    Boundary(shutil, "copymode", failures=ANY_CALL),
    Boundary(Path, "replace", failures=[*ANY_CALL, raises(no_space, answered=True)]),
    Boundary(Path, "unlink", failures=ANY_CALL),
]


def test_a_failed_fix_leaves_pyproject_whole():
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "pyproject.toml"

        def before() -> None:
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

        runs = cases(fix, BOUNDARIES, before=before, second_failures=True)
        happy = next(runs)
        assert happy.result is None
        assert path.read_text() == PRUNED

        def the_fix_raises_what_failed(case: Case[OSError | None]):
            error = case.result
            assert error is not None and error.errno == errno.ENOSPC

        def pyproject_is_either_as_it_was_or_pruned(case: Case[OSError | None]):
            assert path.read_text() in (ORIGINAL, PRUNED)

        def pyproject_keeps_its_permissions(case: Case[OSError | None]):
            assert stat.S_IMODE(path.stat().st_mode) == MODE

        def nothing_else_is_left_unless_removing_the_leftover_failed(
            case: Case[OSError | None],
        ):
            only_when(not case.failed("unlink"))
            assert [p.name for p in Path(directory).iterdir()] == [path.name]

        check(
            runs,
            the_fix_raises_what_failed,
            pyproject_is_either_as_it_was_or_pruned,
            pyproject_keeps_its_permissions,
            nothing_else_is_left_unless_removing_the_leftover_failed,
        )
