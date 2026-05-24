"""Tests for routes added in the SPA/flow refactor:
- routes/flow_library.py  (/api/flows GET / POST / DELETE)
- routes/desktop.py       (/api/desktop/open)
- routes/_security.py     (csrf_guard — also in test_routes_refactor but
                            this file focuses on the new behaviour)
- routes/_limiter.py      (limiter initialises without error)
"""

from __future__ import annotations

import os
import pathlib
import tempfile
import unittest.mock as mock

import flask

from routes.flow_library import flow_library_bp
from routes.desktop import desktop_bp
from routes._security import csrf_guard
from routes._limiter import limiter


# ── helpers ────────────────────────────────────────────────────────────────


def _build_app(data_dir: str | None = None):
    app = flask.Flask(
        __name__,
        root_path=data_dir or os.getcwd(),
        template_folder=os.path.join(os.getcwd(), "templates"),
        static_folder=os.path.join(os.getcwd(), "static"),
    )
    app.before_request(csrf_guard)
    app.register_blueprint(flow_library_bp)
    app.register_blueprint(desktop_bp)
    limiter.init_app(app)
    return app


# ── flow_library ────────────────────────────────────────────────────────────


class TestFlowLibrary:
    def setup_method(self):
        self.tmp = tempfile.mkdtemp()
        self.app = _build_app(self.tmp)
        self.client = self.app.test_client()

    # GET /api/flows — empty store
    def test_get_flows_empty(self):
        r = self.client.get("/api/flows")
        assert r.status_code == 200
        data = r.get_json()
        assert data["flows"] == []
        assert data["activeId"] is None

    # POST /api/flows — write and read back
    def test_post_flows_persist(self):
        payload = {"flows": [{"id": "f1", "name": "My flow"}], "activeId": "f1"}
        r = self.client.post("/api/flows", json=payload)
        assert r.status_code == 200
        assert r.get_json()["ok"] is True
        assert r.get_json()["count"] == 1

        r2 = self.client.get("/api/flows")
        d = r2.get_json()
        assert len(d["flows"]) == 1
        assert d["flows"][0]["id"] == "f1"
        assert d["activeId"] == "f1"

    # POST /api/flows — bad payload
    def test_post_flows_rejects_non_object(self):
        r = self.client.post("/api/flows", json={"not_flows": []})
        assert r.status_code == 400

    def test_post_flows_rejects_flows_not_list(self):
        r = self.client.post("/api/flows", json={"flows": "bad"})
        assert r.status_code == 400

    # POST /api/flows — caps at 50
    def test_post_flows_caps_at_50(self):
        many = [{"id": f"f{i}", "name": f"Flow {i}"} for i in range(100)]
        r = self.client.post("/api/flows", json={"flows": many})
        assert r.get_json()["count"] == 50
        r2 = self.client.get("/api/flows")
        assert len(r2.get_json()["flows"]) == 50

    # DELETE /api/flows
    def test_delete_flows_clears(self):
        self.client.post("/api/flows", json={"flows": [{"id": "x", "name": "X"}]})
        r = self.client.delete("/api/flows")
        assert r.status_code == 200
        assert r.get_json()["ok"] is True
        r2 = self.client.get("/api/flows")
        assert r2.get_json()["flows"] == []

    # POST too large (> 256 KB)
    def test_post_flows_rejects_oversized_payload(self):
        big_flow = {"id": "big", "name": "x" * 300_000}
        r = self.client.post("/api/flows", json={"flows": [big_flow]})
        assert r.status_code == 400
        assert "too large" in r.get_json()["error"]


# ── desktop open ────────────────────────────────────────────────────────────


class TestDesktopOpen:
    def setup_method(self):
        self.tmp = tempfile.mkdtemp()
        self.app = _build_app(self.tmp)
        self.client = self.app.test_client()

    def test_open_missing_path_returns_400(self):
        r = self.client.post("/api/desktop/open", json={})
        assert r.status_code == 400
        body = r.get_json()
        # Structured error format: error + action + code
        assert body["code"] == "VALIDATION"
        assert "path" in body["error"].lower()

    def test_open_nonexistent_path_returns_400(self):
        r = self.client.post("/api/desktop/open", json={"path": "/does/not/exist/xyz"})
        assert r.status_code == 400
        body = r.get_json()
        assert body["code"] == "PATH_NOT_FOUND"

    def test_open_system_path_is_blocked(self):
        for bad in ["/etc", "/bin", "/sys", "/proc"]:
            if os.path.exists(bad):
                r = self.client.post("/api/desktop/open", json={"path": bad})
                assert r.status_code == 400, f"Expected 400 for {bad}"
                body = r.get_json()
                assert body["code"] == "PATH_FORBIDDEN"

    def test_open_valid_path_calls_launcher(self):
        target = pathlib.Path(self.tmp) / "sample.py"
        target.write_text("# hello")
        with mock.patch("subprocess.Popen") as mock_popen:
            r = self.client.post("/api/desktop/open", json={"path": str(target)})
        assert r.status_code == 200
        assert r.get_json()["ok"] is True
        # Popen called once (macOS open / xdg-open)
        assert mock_popen.call_count == 1

    def test_open_valid_directory(self):
        with mock.patch("subprocess.Popen"), mock.patch("os.startfile", create=True):
            r = self.client.post("/api/desktop/open", json={"path": self.tmp})
        assert r.status_code == 200


# ── csrf_guard ──────────────────────────────────────────────────────────────


class TestCsrfGuard:
    """Focused unit tests for the CSRF guard function."""

    def _make_ctx(self, method="POST", origin=None, referer=None):
        app = flask.Flask(__name__)
        with app.test_request_context(
            "/test",
            method=method,
            headers={k: v for k, v in {"Origin": origin, "Referer": referer}.items() if v},
        ):
            return csrf_guard()

    def test_get_request_always_passes(self):
        assert self._make_ctx(method="GET") is None

    def test_post_without_origin_passes(self):
        assert self._make_ctx(method="POST", origin=None) is None

    def test_post_with_loopback_origin_passes(self):
        assert self._make_ctx(method="POST", origin="http://127.0.0.1:5000") is None
        assert self._make_ctx(method="POST", origin="http://localhost:5000") is None

    def test_post_with_external_origin_is_blocked(self):
        result = self._make_ctx(method="POST", origin="https://attacker.example.com")
        assert result is not None
        response, status = result
        assert status == 403

    def test_put_with_external_origin_is_blocked(self):
        result = self._make_ctx(method="PUT", origin="https://evil.io")
        assert result is not None
        _, status = result
        assert status == 403

    def test_delete_with_referer_blocked(self):
        result = self._make_ctx(method="DELETE", referer="https://evil.io/page")
        assert result is not None
        _, status = result
        assert status == 403


# ── limiter ─────────────────────────────────────────────────────────────────


def test_limiter_initialises():
    """Smoke test: limiter module imports and init_app succeeds."""
    app = flask.Flask(__name__)
    limiter.init_app(app)  # should not raise
    assert True
