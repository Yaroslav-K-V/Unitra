"""Tests for src/api.py — the pywebview JS bridge.

The window object is faked so no real GUI/dialog is needed. Filesystem and
subprocess side effects are exercised against tmp paths / mocks.
"""

from __future__ import annotations

import os
import tempfile
import unittest.mock as mock

import webview

from src.api import Api


class _FakeWindow:
    def __init__(self, dialog_result=None):
        self.dialog_result = dialog_result
        self.dialog_calls = []
        self.maximized = False
        self.fullscreen_toggled = False
        self.loaded_url = None

    def maximize(self):
        self.maximized = True

    def toggle_fullscreen(self):
        self.fullscreen_toggled = True

    def create_file_dialog(self, *args, **kwargs):
        self.dialog_calls.append((args, kwargs))
        return self.dialog_result

    def load_url(self, url):
        self.loaded_url = url


def _patch_windows(window):
    return mock.patch.object(webview, "windows", [window] if window else [])


class TestWindowControls:
    def test_maximize_window(self):
        win = _FakeWindow()
        with _patch_windows(win):
            Api().maximize_window()
        assert win.maximized is True

    def test_maximize_window_no_windows_is_noop(self):
        with _patch_windows(None):
            Api().maximize_window()  # should not raise

    def test_toggle_fullscreen(self):
        win = _FakeWindow()
        with _patch_windows(win):
            Api().toggle_fullscreen()
        assert win.fullscreen_toggled is True

    def test_toggle_fullscreen_no_windows_is_noop(self):
        with _patch_windows(None):
            Api().toggle_fullscreen()

    def test_navigate(self):
        win = _FakeWindow()
        with _patch_windows(win):
            Api().navigate("http://localhost:5000/quick")
        assert win.loaded_url == "http://localhost:5000/quick"


class TestOpenFile:
    def test_open_file_reads_selected(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "s.py")
            with open(p, "w", encoding="utf-8") as f:
                f.write("print('hi')")
            win = _FakeWindow(dialog_result=(p,))
            with _patch_windows(win):
                result = Api().open_file()
        assert result == {"code": "print('hi')", "path": p}

    def test_open_file_cancelled_returns_none(self):
        win = _FakeWindow(dialog_result=None)
        with _patch_windows(win):
            assert Api().open_file() is None

    def test_open_file_by_path(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "s.py")
            with open(p, "w", encoding="utf-8") as f:
                f.write("x = 1")
            win = _FakeWindow()
            with _patch_windows(win):
                assert Api().open_file_by_path(p) == {"code": "x = 1", "path": p}


class TestOpenFiles:
    def test_open_files_concatenates_with_headers(self):
        with tempfile.TemporaryDirectory() as d:
            p1 = os.path.join(d, "a.py")
            p2 = os.path.join(d, "b.py")
            with open(p1, "w", encoding="utf-8") as f:
                f.write("A")
            with open(p2, "w", encoding="utf-8") as f:
                f.write("B")
            win = _FakeWindow(dialog_result=(p1, p2))
            with _patch_windows(win):
                result = Api().open_files()
        assert result["paths"] == [p1, p2]
        assert "# --- a.py ---\nA" in result["code"]
        assert "# --- b.py ---\nB" in result["code"]

    def test_open_files_cancelled_returns_none(self):
        win = _FakeWindow(dialog_result=None)
        with _patch_windows(win):
            assert Api().open_files() is None


class TestSaveFile:
    def test_save_file_writes_content_tuple_result(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "out.py")
            win = _FakeWindow(dialog_result=(p,))
            with _patch_windows(win):
                returned = Api().save_file("data", default_name="out.py")
            assert returned == p
            with open(p, encoding="utf-8") as f:
                assert f.read() == "data"

    def test_save_file_writes_content_str_result(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "out.py")
            win = _FakeWindow(dialog_result=p)
            with _patch_windows(win):
                returned = Api().save_file("data")
            assert returned == p
            with open(p, encoding="utf-8") as f:
                assert f.read() == "data"

    def test_save_file_cancelled_returns_none(self):
        win = _FakeWindow(dialog_result=None)
        with _patch_windows(win):
            assert Api().save_file("data") is None


class TestOpenFolder:
    def test_open_folder_returns_first(self):
        win = _FakeWindow(dialog_result=("/some/dir",))
        with _patch_windows(win):
            assert Api().open_folder() == "/some/dir"

    def test_open_folder_cancelled_returns_none(self):
        win = _FakeWindow(dialog_result=None)
        with _patch_windows(win):
            assert Api().open_folder() is None


class TestRevealInFinder:
    def test_no_path_returns_error(self):
        assert Api().reveal_in_finder("")["ok"] is False
        assert Api().reveal_in_finder(None)["ok"] is False  # type: ignore[arg-type]

    def test_non_string_path_returns_error(self):
        result = Api().reveal_in_finder(123)  # type: ignore[arg-type]
        assert result["ok"] is False

    def test_missing_path_returns_error(self):
        result = Api().reveal_in_finder("/definitely/not/here/xyz")
        assert result["ok"] is False
        assert "does not exist" in result["error"]

    def test_reveal_file_invokes_launcher(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "f.py")
            with open(p, "w", encoding="utf-8") as f:
                f.write("x")
            with mock.patch("src.api.subprocess.run") as run, mock.patch("src.api.sys.platform", "linux"):
                result = Api().reveal_in_finder(p)
            assert result == {"ok": True, "path": p}
            # linux non-dir → xdg-open on the parent directory
            args = run.call_args[0][0]
            assert args[0] == "xdg-open"
            assert args[1] == d

    def test_reveal_dir_invokes_launcher(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch("src.api.subprocess.run") as run, mock.patch("src.api.sys.platform", "linux"):
                result = Api().reveal_in_finder(d)
            assert result["ok"] is True
            assert run.call_args[0][0] == ["xdg-open", d]

    def test_reveal_macos_file_uses_open_dash_r(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "f.py")
            with open(p, "w", encoding="utf-8") as f:
                f.write("x")
            with mock.patch("src.api.subprocess.run") as run, mock.patch("src.api.sys.platform", "darwin"):
                Api().reveal_in_finder(p)
            args = run.call_args[0][0]
            assert args[:2] == ["open", "-R"]
            assert args[2] == p

    def test_reveal_windows_file_selects(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "f.py")
            with open(p, "w", encoding="utf-8") as f:
                f.write("x")
            with mock.patch("src.api.subprocess.run") as run, mock.patch("src.api.sys.platform", "win32"):
                Api().reveal_in_finder(p)
            assert run.call_args[0][0] == ["explorer", "/select,", p]

    def test_reveal_handles_subprocess_exception(self):
        with tempfile.TemporaryDirectory() as d:
            with (
                mock.patch("src.api.subprocess.run", side_effect=OSError("boom")),
                mock.patch("src.api.sys.platform", "linux"),
            ):
                result = Api().reveal_in_finder(d)
            assert result["ok"] is False
            assert "boom" in result["error"]
