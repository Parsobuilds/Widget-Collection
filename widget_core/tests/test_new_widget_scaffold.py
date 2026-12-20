"""End-to-end test for scripts/new_widget.py widget scaffold generator."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "new_widget.py"


class NewWidgetScaffoldTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="wc_scaffold_test_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_scaffold_generates_working_widget_and_passing_contract_tests(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "My Weather Widget", "--output-dir", str(self.tmp)],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)

        widget_dir = self.tmp / "my_weather_widget"
        widget_py = widget_dir / "my_weather_widget.py"
        test_dir = widget_dir / "tests"
        self.assertTrue(widget_py.is_file())
        self.assertTrue((test_dir / "test_my_weather_widget.py").is_file())
        self.assertTrue((widget_dir / "README.md").is_file())

        env = dict(os.environ, QT_QPA_PLATFORM="offscreen", APPDATA=str(self.tmp), XDG_CONFIG_HOME=str(self.tmp))
        env.pop("PYTHONPATH", None)

        selftest = subprocess.run(
            [sys.executable, str(widget_py), "--selftest"],
            cwd=str(self.tmp),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(selftest.returncode, 0, msg=selftest.stderr or selftest.stdout)

        tests = subprocess.run(
            [sys.executable, "-m", "unittest", "discover", "-s", str(test_dir), "-p", "test_*.py", "-v"],
            cwd=str(self.tmp),
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(tests.returncode, 0, msg=tests.stderr or tests.stdout)


if __name__ == "__main__":
    unittest.main()
