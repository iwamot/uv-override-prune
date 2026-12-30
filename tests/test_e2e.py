"""The command as a user runs it, with the real `uv lock` and PyPI."""

import shutil
import sys
from pathlib import Path

import pytest

pytest_plugins = ["pytester"]

# Installed beside the Python that runs the tests, and not another on PATH.
COMMAND = Path(sys.executable).with_name("uv-override-prune")
FIXTURES = Path(__file__).parent / "fixtures"

# The fixture uv.lock was produced with `httpx==0.23.0`; the range here is
# what a project looks like once its pin has been relaxed but not relocked.
#
# httpx 0.23.0 requires httpcore<0.16, so without the override `uv lock`
# downgrades httpcore. A from-scratch resolution would upgrade httpx instead
# and report the override as prunable. idna has no upper bound anywhere else,
# which takes the metadata of what depends on it to tell.
PYPROJECT = """\
[project]
name = "exp"
version = "0.1.0"
requires-python = ">=3.12"
dependencies = ["httpx>=0.23"]

[tool.uv]
override-dependencies = [
    "httpcore>=1.0", # needed
    "sniffio>=1", # not needed
    "idna<9999",
]
constraint-dependencies = ["sniffio>=1; python_version >= '3'"]
"""


def test_the_command_prunes_what_is_not_needed_and_tells_of_the_rest(
    pytester: pytest.Pytester,
):
    path = pytester.path / "pyproject.toml"
    path.write_text(PYPROJECT)
    lock = shutil.copy(FIXTURES / "lock_aware" / "uv.lock", pytester.path)
    locked = Path(lock).read_bytes()

    found = pytester.run(COMMAND)
    assert found.ret == 1
    found.stdout.re_match_lines(
        [
            r"=== override-dependencies \(3 entries\) ===",
            r"\[KEEP\]  httpcore>=1\.0  0\.15\.\d+",
            r"\[PRUNE\] sniffio>=1     1\.\S+",
            r"\[KEEP\]  idna<9999      \S+ \(may go past the upper bound later\)",
            r"=== constraint-dependencies \(1 entry\) ===",
            r"\[SKIP\]  sniffio>=1; python_version >= '3'  \(has-marker\)",
            r"Run with --fix to prune entries marked \[PRUNE\]\.",
        ]
    )
    assert path.read_text() == PYPROJECT

    fixed = pytester.run(COMMAND, "--fix", "pyproject.toml")
    assert fixed.ret == 0
    fixed.stdout.fnmatch_lines(["Pruned 1 entry from pyproject.toml."])
    assert path.read_text() == PYPROJECT.replace('    "sniffio>=1", # not needed\n', "")
    assert Path(lock).read_bytes() == locked
    # Nothing that the new text was written to is left beside it.
    assert [*pytester.path.glob("*pyproject*")] == [path]


# Stands for a disk that fills up: no file can grow past the first bytes.
FIX_WITH_NO_SPACE = """
import resource, sys
from uv_override_prune.audit_service import apply_fix
resource.setrlimit(resource.RLIMIT_FSIZE, (100, 100))
try:
    apply_fix(sys.argv[1], {"override-dependencies": ["sniffio>=1"]})
except OSError as error:
    sys.exit(error.strerror)
"""


def test_a_fix_that_cannot_be_written_leaves_pyproject_whole(
    pytester: pytest.Pytester,
):
    path = pytester.path / "pyproject.toml"
    path.write_text(PYPROJECT)
    failed = pytester.run(sys.executable, "-B", "-c", FIX_WITH_NO_SPACE, path)
    assert failed.errlines == ["File too large"]
    assert path.read_text() == PYPROJECT
    # Nothing that the new text was written to is left beside it.
    assert [*pytester.path.glob("*pyproject*")] == [path]
