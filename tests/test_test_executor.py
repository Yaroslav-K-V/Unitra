"""Tests for src/infrastructure/test_executor.py (SubprocessTestExecutor).

Subprocess invocation is mocked so no real pytest child process runs. Covers
coverage parsing, the pytest-availability guard, temp-file writing/cleanup,
argument assembly, and timeout handling.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest.mock as mock

import pytest

from src.application.exceptions import DependencyError
from src.infrastructure.test_executor import SubprocessTestExecutor


def _completed(returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


class TestExtractCoverage:
    def test_extracts_total_percentage(self):
        out = "some line\nTOTAL      100     10    90%\n"
        assert SubprocessTestExecutor._extract_coverage(out) == "90%"

    def test_returns_none_without_total(self):
        assert SubprocessTestExecutor._extract_coverage("no totals here") is None

    def test_indented_total_is_matched(self):
        assert SubprocessTestExecutor._extract_coverage("   TOTAL 1 0 100%") == "100%"


class TestEnsurePytest:
    def test_raises_when_pytest_absent(self):
        ex = SubprocessTestExecutor(timeout=5, fallback_dir=tempfile.gettempdir())
        with (
            mock.patch("src.infrastructure.test_executor.shutil.which", return_value=None),
            mock.patch.object(SubprocessTestExecutor, "_module_available", return_value=False),
        ):
            with pytest.raises(DependencyError):
                ex._ensure_pytest()

    def test_passes_when_on_path(self):
        ex = SubprocessTestExecutor(timeout=5, fallback_dir=tempfile.gettempdir())
        with mock.patch("src.infrastructure.test_executor.shutil.which", return_value="/usr/bin/pytest"):
            ex._ensure_pytest()  # no raise

    def test_passes_when_module_available(self):
        ex = SubprocessTestExecutor(timeout=5, fallback_dir=tempfile.gettempdir())
        with (
            mock.patch("src.infrastructure.test_executor.shutil.which", return_value=None),
            mock.patch.object(SubprocessTestExecutor, "_module_available", return_value=True),
        ):
            ex._ensure_pytest()  # no raise


class TestModuleAvailable:
    def test_true_on_zero_return(self):
        with mock.patch("src.infrastructure.test_executor.subprocess.run", return_value=_completed(0)):
            assert SubprocessTestExecutor._module_available("pytest") is True

    def test_false_on_nonzero_return(self):
        with mock.patch("src.infrastructure.test_executor.subprocess.run", return_value=_completed(1)):
            assert SubprocessTestExecutor._module_available("nope") is False


class TestRun:
    def setup_method(self):
        self.tmp = tempfile.mkdtemp()
        self.ex = SubprocessTestExecutor(timeout=30, fallback_dir=self.tmp)

    def test_run_writes_temp_file_and_cleans_up(self):
        captured = {}

        def fake_run(cmd, *a, **k):
            # last positional arg group holds the test path
            captured["cmd"] = cmd
            captured["existed_during_run"] = os.path.isfile(cmd[cmd.index("pytest") + 1])
            return _completed(returncode=0, stdout="TOTAL 1 0 100%")

        with (
            mock.patch.object(SubprocessTestExecutor, "_ensure_pytest"),
            mock.patch.object(SubprocessTestExecutor, "_module_available", return_value=False),
            mock.patch("src.infrastructure.test_executor.subprocess.run", side_effect=fake_run),
        ):
            result = self.ex.run("def test_ok():\n    assert True", work_dir=None)

        assert result.returncode == 0
        assert result.coverage == "100%"
        assert captured["existed_during_run"] is True
        # Temp file removed afterwards.
        tmp_path = captured["cmd"][captured["cmd"].index("pytest") + 1]
        assert not os.path.exists(tmp_path)

    def test_run_adds_cov_args_when_coverage_available(self):
        captured = {}

        def fake_run(cmd, *a, **k):
            captured["cmd"] = cmd
            return _completed(returncode=0)

        with (
            mock.patch.object(SubprocessTestExecutor, "_ensure_pytest"),
            mock.patch.object(SubprocessTestExecutor, "_module_available", return_value=True),
            mock.patch("src.infrastructure.test_executor.subprocess.run", side_effect=fake_run),
        ):
            self.ex.run("x", work_dir=None)

        assert "--cov" in captured["cmd"]
        assert "--cov-report=term-missing" in captured["cmd"]

    def test_run_omits_cov_args_without_coverage(self):
        captured = {}

        def fake_run(cmd, *a, **k):
            captured["cmd"] = cmd
            return _completed(returncode=0)

        with (
            mock.patch.object(SubprocessTestExecutor, "_ensure_pytest"),
            mock.patch.object(SubprocessTestExecutor, "_module_available", return_value=False),
            mock.patch("src.infrastructure.test_executor.subprocess.run", side_effect=fake_run),
        ):
            self.ex.run("x", work_dir=None)

        assert "--cov" not in captured["cmd"]

    def test_run_combines_stdout_and_stderr(self):
        with (
            mock.patch.object(SubprocessTestExecutor, "_ensure_pytest"),
            mock.patch.object(SubprocessTestExecutor, "_module_available", return_value=False),
            mock.patch(
                "src.infrastructure.test_executor.subprocess.run",
                return_value=_completed(returncode=1, stdout="OUT", stderr="ERR"),
            ),
        ):
            result = self.ex.run("x", work_dir=None)
        assert result.output == "OUTERR"
        assert result.returncode == 1

    def test_run_timeout_raises(self):
        with (
            mock.patch.object(SubprocessTestExecutor, "_ensure_pytest"),
            mock.patch.object(SubprocessTestExecutor, "_module_available", return_value=False),
            mock.patch(
                "src.infrastructure.test_executor.subprocess.run",
                side_effect=subprocess.TimeoutExpired(cmd="pytest", timeout=30),
            ),
        ):
            with pytest.raises(TimeoutError):
                self.ex.run("x", work_dir=None)


class TestRunMultiple:
    def setup_method(self):
        self.tmp = tempfile.mkdtemp()
        self.ex = SubprocessTestExecutor(timeout=30, fallback_dir=self.tmp)

    def test_run_multiple_passes_all_paths(self):
        captured = {}

        def fake_run(cmd, *a, **k):
            captured["cmd"] = cmd
            captured["paths"] = [c for c in cmd if c.endswith(".py")]
            captured["all_exist"] = all(os.path.isfile(p) for p in captured["paths"])
            return _completed(returncode=0)

        with (
            mock.patch.object(SubprocessTestExecutor, "_ensure_pytest"),
            mock.patch.object(SubprocessTestExecutor, "_module_available", return_value=False),
            mock.patch("src.infrastructure.test_executor.subprocess.run", side_effect=fake_run),
        ):
            result = self.ex.run_multiple(["mod one", "mod two"], work_dir=None)

        assert result.returncode == 0
        assert len(captured["paths"]) == 2
        assert captured["all_exist"] is True
        # The TemporaryDirectory is cleaned up after the call.
        assert not any(os.path.exists(p) for p in captured["paths"])
