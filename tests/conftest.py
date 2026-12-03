"""tests/conftest.py: lets `pytest tests/` run the test scripts instead of crashing on them.

The files in this folder are scripts: they run their checks when they are started and end with sys.exit().
Importing one (which is what pytest normally does) would stop pytest itself, so pytest ended with an INTERNALERROR.
This file makes pytest start each test_*.py as its own program instead and count it as passed when it exits 0.
A file that skips itself (a missing library, running as root) prints "SKIP:" and exits 0, so it counts as passed.
You can still run any one of them directly: python3 tests/test_14_core.py
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

#: Seconds one script may run. The slowest (the stress run) is far inside this.
SCRIPT_TIMEOUT = 900


def pytest_pycollect_makemodule(module_path: Path, parent: pytest.Collector):
    """Take over test_*.py files (pytest calls this before it would import them).

    Called by: pytest, once for every file whose name matches test_*.py.
    """
    if module_path.name.startswith("test_") and module_path.suffix == ".py":
        return ScriptFile.from_parent(parent, path=module_path)
    return None


class ScriptFile(pytest.File):
    """One test script: it makes a single test, "run the script".

    Called by: pytest_pycollect_makemodule().
    """

    def collect(self):
        """Yield the one test for this script.

        Called by: pytest.
        """
        yield ScriptItem.from_parent(self, name=self.path.name)


class ScriptItem(pytest.Item):
    """Runs the script in a child Python and fails when it exits with anything but 0.

    Called by: ScriptFile.collect().
    """

    def runtest(self) -> None:
        """Start the script from the project folder; its output is shown when it fails.

        Called by: pytest.
        """
        project = self.path.parent.parent
        done = subprocess.run([sys.executable, str(self.path)], cwd=project, capture_output=True, text=True,
                              timeout=SCRIPT_TIMEOUT, env=dict(os.environ), check=False)
        if done.returncode != 0:
            raise ScriptFailed(done.returncode, (done.stdout or "")[-4000:] + (done.stderr or "")[-2000:])

    def repr_failure(self, excinfo, style=None):
        """The text pytest shows for a failed script: its exit code and the end of its output.

        Called by: pytest.
        """
        if isinstance(excinfo.value, ScriptFailed):
            return f"{self.name} exited {excinfo.value.code}\n{excinfo.value.output}"
        return super().repr_failure(excinfo, style)

    def reportinfo(self):
        """Where pytest says the test lives.

        Called by: pytest.
        """
        return self.path, 0, f"script {self.name}"


class ScriptFailed(Exception):
    """A test script exited with a non-zero code. Raised by ScriptItem.runtest().

    Called by: ScriptItem.runtest().
    """

    def __init__(self, code: int, output: str) -> None:
        """Keep the exit code and the end of the output.

        Called by: ScriptItem.runtest().
        """
        super().__init__(f"exit {code}")
        self.code = code
        self.output = output
