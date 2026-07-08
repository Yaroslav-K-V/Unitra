"""End-to-end tests covering full user-visible flows.

Unlike the per-route unit tests in test_routes_refactor.py, these tests chain
real handlers together to catch integration bugs (mis-shaped payloads passed
between endpoints, stale container state, etc.).  All AI/subprocess work is
mocked at the *container* boundary so the chain stays deterministic and fast.

Covered chains:
  1. settings → save → reload         (round-trip; debug flag wired through)
  2. /generate (AST)  → /run-tests    (generate then execute scaffold)
  3. /api/flows lifecycle             (POST → GET → POST(update) → DELETE → GET)
  4. /api/desktop/open                (validation chain end-to-end)
  5. error responses use new structured format (error/action/code)
"""

from __future__ import annotations

import os
import unittest.mock as mock

import flask

from routes._security import csrf_guard
from routes._limiter import limiter
from routes._errors import set_debug_mode
from routes.generate import generate_bp
from routes.runner import runner_bp
from routes.desktop import desktop_bp
from routes.flow_library import flow_library_bp
from src.application.ai_policy import AiPolicy


# ── Shared stub container ───────────────────────────────────────────────────


class _StubContainer:
    """Minimal in-memory container that supports the E2E chains."""

    def __init__(self):
        self._settings = {
            "provider": "ollama",
            "model": "llama3.2",
            "api_key": "x",
            "base_url": "http://localhost:11434/v1/",
            "show_hints": True,
            "debug": False,
        }

    class _ScanResult:
        def __init__(self, n):
            self.count = n

    class _GenResult:
        def __init__(self, code, fns=1):
            self.test_code = code
            self.conftest_code = ""
            self.functions_found = fns
            self.classes_found = 0
            self.tests_generated = fns
            self.files_scanned = 0

    class _RunResult:
        def __init__(self, output="1 passed", rc=0, cov=None):
            self.output = output
            self.returncode = rc
            self.coverage = cov

    # ── service slots used by routes ──
    @property
    def generation(self):
        outer = self

        class _S:
            def scan_count(self, folder):
                return outer._ScanResult(3)

            def generate_from_code(self, code):
                # Tiny but valid pytest scaffold
                return outer._GenResult("import pytest\n\ndef test_smoke():\n    assert True\n")

        return _S()

    @property
    def ai_generation(self):
        outer = self

        class _S:
            def generate_from_code(self, code):
                return outer._GenResult("import pytest\n\ndef test_ai_smoke():\n    assert 1 == 1\n")

            def stream_from_code(self, code):
                yield "import "
                yield "pytest\n"

        return _S()

    @property
    def test_runner(self):
        outer = self

        class _S:
            def run_tests(self, request):
                # Pretend pytest ran successfully on whatever was passed.
                return outer._RunResult(output="1 passed in 0.01s", rc=0)

        return _S()

    @property
    def settings(self):
        outer = self

        class _S:
            def load_settings(_self):
                s = outer._settings
                return type(
                    "R",
                    (),
                    {
                        "saved": False,
                        "provider": s["provider"],
                        "model": s["model"],
                        "api_key_set": bool(s["api_key"]),
                        "openai_api_key_set": False,
                        "openrouter_api_key_set": False,
                        "ollama_api_key_set": True,
                        "base_url": s["base_url"],
                        "show_hints": s["show_hints"],
                        "debug": s["debug"],
                        "ai_policy": AiPolicy(),
                    },
                )()

            def save_settings(_self, req):
                if req.provider:
                    outer._settings["provider"] = req.provider
                if req.model:
                    outer._settings["model"] = req.model
                if req.api_key:
                    outer._settings["api_key"] = req.api_key
                if req.base_url:
                    outer._settings["base_url"] = req.base_url
                if req.show_hints is not None:
                    outer._settings["show_hints"] = req.show_hints
                if req.debug is not None:
                    outer._settings["debug"] = req.debug
                return type(
                    "R",
                    (),
                    {
                        "saved": True,
                        "provider": outer._settings["provider"],
                        "model": outer._settings["model"],
                        "api_key_set": True,
                        "openai_api_key_set": False,
                        "openrouter_api_key_set": False,
                        "ollama_api_key_set": True,
                        "base_url": outer._settings["base_url"],
                        "show_hints": outer._settings["show_hints"],
                        "debug": outer._settings["debug"],
                        "ai_policy": AiPolicy(),
                    },
                )()

        return _S()

    @property
    def recent(self):
        class _S:
            def list_recent(_self):
                return []

            def add_recent(_self, p):
                pass

        return _S()


def _build_app(tmp_root=None):
    app = flask.Flask(
        __name__,
        root_path=tmp_root or os.getcwd(),
        template_folder=os.path.join(os.getcwd(), "templates"),
        static_folder=os.path.join(os.getcwd(), "static"),
    )
    app.before_request(csrf_guard)
    app.register_blueprint(generate_bp)
    app.register_blueprint(runner_bp)
    app.register_blueprint(desktop_bp)
    app.register_blueprint(flow_library_bp)
    limiter.init_app(app)
    return app


def _patch_container(monkeypatch, stub):
    """Patch get_container in every route module to return the same stub."""
    import routes.generate as g
    import routes.runner as r
    import routes.desktop as d

    monkeypatch.setattr(g, "get_container", lambda: stub)
    monkeypatch.setattr(r, "get_container", lambda: stub)
    monkeypatch.setattr(d, "get_container", lambda: stub)
    # reset_container is called in settings_save — make it a no-op so the stub persists.
    monkeypatch.setattr(g, "reset_container", lambda: None)


# ═══════════════════════════════════════════════════════════════════════════
# E2E 1 — settings save/reload round-trip (incl. debug toggle)
# ═══════════════════════════════════════════════════════════════════════════


def test_e2e_settings_debug_toggle_round_trips(monkeypatch):
    stub = _StubContainer()
    app = _build_app()
    _patch_container(monkeypatch, stub)
    client = app.test_client()

    # initial debug is False
    assert stub._settings["debug"] is False

    # enable debug via API
    r = client.post(
        "/settings/save",
        json={
            "provider": "ollama",
            "model": "llama3.2",
            "debug": True,
        },
    )
    assert r.status_code == 200, r.get_json()
    data = r.get_json()
    assert data["ok"] is True
    assert data["debug"] is True

    # stub now reflects the change (i.e. settings layer was hit)
    assert stub._settings["debug"] is True

    # turn it back off — make sure False isn't ignored as "missing"
    r2 = client.post("/settings/save", json={"debug": False})
    assert r2.get_json()["debug"] is False
    assert stub._settings["debug"] is False
    set_debug_mode(False)  # leave global clean for other tests


# ═══════════════════════════════════════════════════════════════════════════
# E2E 2 — generate AST scaffold → run pytest on it
# ═══════════════════════════════════════════════════════════════════════════


def test_e2e_generate_then_run_chain(monkeypatch):
    stub = _StubContainer()
    app = _build_app()
    _patch_container(monkeypatch, stub)
    client = app.test_client()

    # Step 1: generate scaffold from source
    gen = client.post("/generate", json={"code": "def add(a, b):\n    return a + b\n"})
    assert gen.status_code == 200
    test_code = gen.get_json()["test_code"]
    assert "import pytest" in test_code
    assert "def test_" in test_code

    # Step 2: feed the generated scaffold straight to /run-tests
    run = client.post("/run-tests", json={"test_code": test_code})
    assert run.status_code == 200, run.get_json()
    result = run.get_json()
    assert result["returncode"] == 0
    assert "passed" in result["output"]


# ═══════════════════════════════════════════════════════════════════════════
# E2E 3 — flow library lifecycle
# ═══════════════════════════════════════════════════════════════════════════


def test_e2e_flow_library_lifecycle(tmp_path):
    app = _build_app(str(tmp_path))
    client = app.test_client()

    # 1. starts empty
    assert client.get("/api/flows").get_json()["flows"] == []

    # 2. POST a flow
    r1 = client.post(
        "/api/flows",
        json={
            "flows": [{"id": "f1", "name": "Initial flow", "nodes": []}],
            "activeId": "f1",
        },
    )
    assert r1.get_json()["ok"] is True

    # 3. GET it back
    g1 = client.get("/api/flows").get_json()
    assert len(g1["flows"]) == 1
    assert g1["flows"][0]["name"] == "Initial flow"
    assert g1["activeId"] == "f1"

    # 4. UPDATE: add a second flow, switch active
    r2 = client.post(
        "/api/flows",
        json={
            "flows": [
                {"id": "f1", "name": "Initial flow", "nodes": []},
                {"id": "f2", "name": "Second flow", "nodes": [{"id": "n1"}]},
            ],
            "activeId": "f2",
        },
    )
    assert r2.get_json()["count"] == 2

    g2 = client.get("/api/flows").get_json()
    assert len(g2["flows"]) == 2
    assert g2["activeId"] == "f2"
    assert g2["flows"][1]["nodes"] == [{"id": "n1"}]

    # 5. DELETE clears everything
    client.delete("/api/flows")
    assert client.get("/api/flows").get_json()["flows"] == []


# ═══════════════════════════════════════════════════════════════════════════
# E2E 4 — desktop open: structured error shape on the new format
# ═══════════════════════════════════════════════════════════════════════════


def test_e2e_desktop_open_returns_structured_error():
    app = _build_app()
    client = app.test_client()

    # Missing path → structured error
    r = client.post("/api/desktop/open", json={})
    assert r.status_code == 400
    body = r.get_json()
    assert body["code"] == "VALIDATION"
    assert body["error"]
    assert body["action"]
    # debug mode off → no traceback included
    assert "details" not in body or "traceback" not in body.get("details", {})

    # Non-existent path → structured error with details
    r2 = client.post("/api/desktop/open", json={"path": "/does/not/exist/__nope__"})
    assert r2.status_code == 400
    body2 = r2.get_json()
    assert body2["code"] == "PATH_NOT_FOUND"
    assert "different" in body2["action"].lower() or "pick" in body2["action"].lower()


def test_e2e_desktop_open_debug_mode_attaches_traceback(monkeypatch, tmp_path):
    """When debug mode is on, error responses include details.traceback."""
    set_debug_mode(True)
    try:
        app = _build_app()
        client = app.test_client()
        # Trigger an OSError path by mocking Popen to raise
        target = tmp_path / "x.py"
        target.write_text("# hi")
        with (
            mock.patch("subprocess.Popen", side_effect=OSError("boom")),
            mock.patch("os.startfile", create=True, side_effect=OSError("boom")),
        ):
            r = client.post("/api/desktop/open", json={"path": str(target)})
        assert r.status_code == 500
        body = r.get_json()
        assert body["code"] == "INTERNAL"
        assert "details" in body
        assert "traceback" in body["details"]
        assert "OSError" in body["details"]["traceback"]
    finally:
        set_debug_mode(False)


# ═══════════════════════════════════════════════════════════════════════════
# E2E 5 — AI retry helper classifies errors and stops retrying on terminal
# ═══════════════════════════════════════════════════════════════════════════


def test_ai_retry_classifies_rate_limit_and_eventually_raises():
    from agent.main import _call_with_retry, AiCallError, _classify_error

    # Classification
    assert _classify_error(Exception("HTTP 429 Too Many Requests")) == "AI_RATE_LIMIT"
    assert _classify_error(TimeoutError("read timed out")) == "AI_TIMEOUT"
    assert _classify_error(ConnectionError("connection refused")) == "AI_UNAVAILABLE"

    # All-attempts-failed raises AiCallError with code
    calls = {"n": 0}

    def always_fails():
        calls["n"] += 1
        raise Exception("429 rate limit")

    import pytest

    with pytest.raises(AiCallError) as ei:
        _call_with_retry(always_fails, max_attempts=2, base_delay=0.001)
    assert ei.value.code == "AI_RATE_LIMIT"
    assert calls["n"] == 2


def test_ai_retry_succeeds_on_second_attempt():
    from agent.main import _call_with_retry

    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] == 1:
            raise TimeoutError("timed out")
        return "ok"

    result = _call_with_retry(flaky, max_attempts=3, base_delay=0.001)
    assert result == "ok"
    assert calls["n"] == 2


def test_ai_retry_does_not_retry_terminal_client_errors():
    """Auth / bad-request failures are terminal — retrying can't fix them, so
    _call_with_retry must raise after a single attempt."""
    from agent.main import _call_with_retry, AiCallError, _classify_error, _is_retryable

    assert _classify_error(Exception("Error code: 401 - invalid api key")) == "AI_AUTH"
    assert _classify_error(Exception("HTTP 400 Bad Request")) == "AI_INVALID_REQUEST"
    assert _classify_error(Exception("model_not_found: 404 not found")) == "AI_INVALID_REQUEST"
    assert _is_retryable("AI_AUTH") is False
    assert _is_retryable("AI_INVALID_REQUEST") is False

    import pytest

    for message, expected_code in (("401 unauthorized", "AI_AUTH"), ("400 invalid request", "AI_INVALID_REQUEST")):
        calls = {"n": 0}

        def fails():
            calls["n"] += 1
            raise Exception(message)

        with pytest.raises(AiCallError) as ei:
            _call_with_retry(fails, max_attempts=3, base_delay=0.001)
        assert ei.value.code == expected_code
        assert calls["n"] == 1  # no retries on terminal errors
