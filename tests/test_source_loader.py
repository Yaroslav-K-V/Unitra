"""Tests for src/infrastructure/source_loader.py.

Covers file/folder/path loading, the skip-dir + test-file filters, the mtime/
size content cache, and ValidationError paths.
"""

from __future__ import annotations

import os
import tempfile

import pytest

from src.application.exceptions import ValidationError
from src.infrastructure.source_loader import SourceLoader


def _write(path: str, content: str) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    return path


class TestLoadFile:
    def setup_method(self):
        self.tmp = tempfile.mkdtemp()
        self.loader = SourceLoader(skip_dirs=set())

    def test_load_file_returns_bundle(self):
        p = _write(os.path.join(self.tmp, "a.py"), "x = 1")
        bundle = self.loader.load_file(p)
        assert bundle.source_code == "x = 1"
        assert bundle.files_scanned == 1
        assert bundle.paths == [p]

    def test_load_file_missing_raises(self):
        with pytest.raises(ValidationError):
            self.loader.load_file(os.path.join(self.tmp, "nope.py"))


class TestLoadPaths:
    def setup_method(self):
        self.tmp = tempfile.mkdtemp()
        self.loader = SourceLoader(skip_dirs=set())

    def test_load_paths_concatenates_with_headers(self):
        p1 = _write(os.path.join(self.tmp, "a.py"), "A")
        p2 = _write(os.path.join(self.tmp, "b.py"), "B")
        bundle = self.loader.load_paths([p1, p2])
        assert bundle.files_scanned == 2
        assert bundle.paths == [p1, p2]
        assert "# --- a.py ---\nA" in bundle.source_code
        assert "# --- b.py ---\nB" in bundle.source_code

    def test_load_paths_skips_missing(self):
        p1 = _write(os.path.join(self.tmp, "a.py"), "A")
        bundle = self.loader.load_paths([p1, os.path.join(self.tmp, "missing.py")])
        assert bundle.files_scanned == 1
        assert bundle.paths == [p1]

    def test_load_paths_empty(self):
        bundle = self.loader.load_paths([])
        assert bundle.files_scanned == 0
        assert bundle.source_code == ""


class TestListPythonFiles:
    def setup_method(self):
        self.tmp = tempfile.mkdtemp()
        self.loader = SourceLoader(skip_dirs={".venv", "node_modules"})

    def test_lists_only_python_sorted(self):
        _write(os.path.join(self.tmp, "b.py"), "b")
        _write(os.path.join(self.tmp, "a.py"), "a")
        _write(os.path.join(self.tmp, "readme.txt"), "t")
        files = self.loader.list_python_files(self.tmp, include_tests=True)
        assert [os.path.basename(f) for f in files] == ["a.py", "b.py"]

    def test_skips_configured_dirs(self):
        _write(os.path.join(self.tmp, "keep.py"), "k")
        _write(os.path.join(self.tmp, ".venv", "lib.py"), "v")
        _write(os.path.join(self.tmp, "node_modules", "m.py"), "m")
        files = self.loader.list_python_files(self.tmp, include_tests=True)
        assert [os.path.basename(f) for f in files] == ["keep.py"]

    def test_excludes_test_files_when_disabled(self):
        _write(os.path.join(self.tmp, "mod.py"), "m")
        _write(os.path.join(self.tmp, "test_mod.py"), "t")
        files = self.loader.list_python_files(self.tmp, include_tests=False)
        assert [os.path.basename(f) for f in files] == ["mod.py"]

    def test_includes_test_files_when_enabled(self):
        _write(os.path.join(self.tmp, "mod.py"), "m")
        _write(os.path.join(self.tmp, "test_mod.py"), "t")
        files = self.loader.list_python_files(self.tmp, include_tests=True)
        assert {os.path.basename(f) for f in files} == {"mod.py", "test_mod.py"}

    def test_invalid_folder_raises(self):
        with pytest.raises(ValidationError):
            self.loader.list_python_files(os.path.join(self.tmp, "nope"), include_tests=True)


class TestLoadFolder:
    def setup_method(self):
        self.tmp = tempfile.mkdtemp()
        self.loader = SourceLoader(skip_dirs=set())

    def test_load_folder_bundles_all(self):
        _write(os.path.join(self.tmp, "a.py"), "def f():\n    return 1")
        _write(os.path.join(self.tmp, "b.py"), "def g():\n    return 2")
        bundle = self.loader.load_folder(self.tmp, include_tests=True)
        assert bundle.files_scanned == 2
        assert bundle.folder == self.tmp
        assert "# --- a.py ---" in bundle.source_code

    def test_load_folder_definitions_only(self):
        _write(
            os.path.join(self.tmp, "a.py"),
            "import os\nRUNTIME = compute()\n\ndef f():\n    return 1",
        )
        bundle = self.loader.load_folder(self.tmp, include_tests=True, definitions_only_mode=True)
        # Defs + imports are kept; module-level statements are stripped.
        assert "def f" in bundle.source_code
        assert "import os" in bundle.source_code
        assert "RUNTIME = compute()" not in bundle.source_code

    def test_load_folder_invalid_raises(self):
        with pytest.raises(ValidationError):
            self.loader.load_folder(os.path.join(self.tmp, "nope"), include_tests=True)


class TestCountPythonFiles:
    def setup_method(self):
        self.tmp = tempfile.mkdtemp()
        self.loader = SourceLoader(skip_dirs=set())

    def test_count(self):
        _write(os.path.join(self.tmp, "a.py"), "a")
        _write(os.path.join(self.tmp, "b.py"), "b")
        assert self.loader.count_python_files(self.tmp, include_tests=True) == 2

    def test_count_invalid_raises(self):
        with pytest.raises(ValidationError):
            self.loader.count_python_files(os.path.join(self.tmp, "nope"), include_tests=True)


class TestReadCache:
    def setup_method(self):
        self.tmp = tempfile.mkdtemp()
        self.loader = SourceLoader(skip_dirs=set())

    def test_cache_hit_avoids_reread(self):
        p = _write(os.path.join(self.tmp, "a.py"), "original")
        assert self.loader.load_file(p).source_code == "original"
        # Overwrite bytes but forge the original signature (same mtime + size)
        sig = SourceLoader._file_signature(p)
        with open(p, "w", encoding="utf-8") as f:
            f.write("changed!")  # same length as "original"
        os.utime(p, ns=(sig[0], sig[0]))
        # Signature unchanged → cached content returned.
        assert self.loader.load_file(p).source_code == "original"

    def test_cache_refreshes_on_change(self):
        p = _write(os.path.join(self.tmp, "a.py"), "one")
        assert self.loader.load_file(p).source_code == "one"
        with open(p, "w", encoding="utf-8") as f:
            f.write("two-longer")
        assert self.loader.load_file(p).source_code == "two-longer"
