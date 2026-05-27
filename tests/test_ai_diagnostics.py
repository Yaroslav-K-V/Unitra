"""Tests for /api/ai/test-connection and /api/ai/models."""

from __future__ import annotations

import json
import unittest.mock as mock
import urllib.error

import flask
import pytest

from routes._errors import register_error_handlers
from routes._limiter import limiter
from routes._security import csrf_guard
from routes.ai_diagnostics import _MODELS_CACHE, ai_diagnostics_bp


@pytest.fixture
def app(monkeypatch):
    _MODELS_CACHE.clear()
    monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    a = flask.Flask(__name__)
    a.before_request(csrf_guard)
    register_error_handlers(a)
    limiter.init_app(a)
    a.register_blueprint(ai_diagnostics_bp)
    return a


@pytest.fixture
def client(app):
    return app.test_client()


# ── /api/ai/test-connection ────────────────────────────────────────────────


class TestConnection:
    def test_rejects_unknown_provider(self, client):
        r = client.post("/api/ai/test-connection", json={"provider": "claude-direct"})
        assert r.status_code == 400
        assert r.get_json()["code"] == "VALIDATION"

    def test_openai_without_key_is_misconfigured(self, client):
        r = client.post("/api/ai/test-connection", json={"provider": "openai"})
        body = r.get_json()
        assert r.status_code == 200  # status reported in body, not HTTP code
        assert body["status"] == "misconfigured"
        assert "api key" in body["error"].lower()

    def test_ok_response_when_provider_returns_models(self, client):
        fake_data = json.dumps({"data": [{"id": "llama3.3"}, {"id": "qwen2.5-coder"}]}).encode()
        fake_resp = mock.MagicMock()
        fake_resp.read.return_value = fake_data
        fake_resp.__enter__ = lambda s: s
        fake_resp.__exit__ = lambda *a: None
        with mock.patch("urllib.request.urlopen", return_value=fake_resp):
            r = client.post(
                "/api/ai/test-connection",
                json={
                    "provider": "ollama",
                    "base_url": "http://localhost:11434/v1/",
                },
            )
        body = r.get_json()
        assert body["status"] == "ok"
        assert body["models_count"] == 2
        assert body["provider"] == "ollama"
        assert "ms" in body

    def test_auth_failed_on_401(self, client):
        err = urllib.error.HTTPError("http://x", 401, "Unauthorized", {}, None)
        with mock.patch("urllib.request.urlopen", side_effect=err):
            r = client.post(
                "/api/ai/test-connection",
                json={
                    "provider": "openai",
                    "api_key": "sk-bad",
                },
            )
        body = r.get_json()
        assert body["status"] == "auth_failed"
        assert "key" in body["action"].lower()

    def test_misconfigured_on_404(self, client):
        err = urllib.error.HTTPError("http://x", 404, "Not Found", {}, None)
        with mock.patch("urllib.request.urlopen", side_effect=err):
            r = client.post(
                "/api/ai/test-connection",
                json={
                    "provider": "ollama",
                    "base_url": "http://localhost:11434",
                },
            )
        body = r.get_json()
        assert body["status"] == "misconfigured"
        assert "/models" in body["error"] or "url" in body["error"].lower()

    def test_unreachable_on_connection_error(self, client):
        err = urllib.error.URLError("connection refused")
        with mock.patch("urllib.request.urlopen", side_effect=err):
            r = client.post(
                "/api/ai/test-connection",
                json={
                    "provider": "ollama",
                    "base_url": "http://localhost:11434/v1/",
                },
            )
        body = r.get_json()
        assert body["status"] == "unreachable"


# ── /api/ai/models ─────────────────────────────────────────────────────────


class TestListModels:
    def test_rejects_unknown_provider(self, client):
        r = client.get("/api/ai/models?provider=invented")
        assert r.status_code == 400

    def test_fallback_when_no_credentials(self, client):
        # No API key set → no point hitting the network, return empty fallback.
        r = client.get("/api/ai/models?provider=openai")
        body = r.get_json()
        assert body["source"] == "fallback"
        assert body["fallback_reason"] == "missing_credentials"
        assert body["models"] == []

    def test_returns_models_from_provider(self, client, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
        fake = json.dumps(
            {
                "data": [
                    {"id": "gpt-5.4"},
                    {"id": "gpt-5.4-mini"},
                    {"id": "o4-mini"},
                ]
            }
        ).encode()
        resp = mock.MagicMock()
        resp.read.return_value = fake
        resp.__enter__ = lambda s: s
        resp.__exit__ = lambda *a: None
        with mock.patch("urllib.request.urlopen", return_value=resp):
            r = client.get("/api/ai/models?provider=openai")
        body = r.get_json()
        assert body["source"] == "provider"
        assert len(body["models"]) == 3
        ids = [m["id"] for m in body["models"]]
        # Sorted alphabetically
        assert ids == sorted(ids)
        # Family tagged
        assert all(m["family"] == "openai" for m in body["models"])

    def test_caches_subsequent_requests(self, client, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
        fake = json.dumps({"data": [{"id": "gpt-5.4"}]}).encode()
        resp = mock.MagicMock()
        resp.read.return_value = fake
        resp.__enter__ = lambda s: s
        resp.__exit__ = lambda *a: None
        with mock.patch("urllib.request.urlopen", return_value=resp) as opener:
            r1 = client.get("/api/ai/models?provider=openai")
            r2 = client.get("/api/ai/models?provider=openai")
        assert r1.get_json()["cached"] is False
        assert r2.get_json()["cached"] is True
        assert r2.get_json()["source"] == "cache"
        # Network was only hit once
        assert opener.call_count == 1

    def test_fresh_bypasses_cache(self, client, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
        fake = json.dumps({"data": [{"id": "gpt-5.4"}]}).encode()
        resp = mock.MagicMock()
        resp.read.return_value = fake
        resp.__enter__ = lambda s: s
        resp.__exit__ = lambda *a: None
        with mock.patch("urllib.request.urlopen", return_value=resp) as opener:
            client.get("/api/ai/models?provider=openai")
            r = client.get("/api/ai/models?provider=openai&fresh=1")
        assert r.get_json()["cached"] is False
        assert opener.call_count == 2

    def test_fallback_on_provider_error(self, client, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("boom")):
            r = client.get("/api/ai/models?provider=openai")
        body = r.get_json()
        assert body["source"] == "fallback"
        assert "boom" in body["fallback_reason"]
        assert body["models"] == []

    def test_family_classifier(self):
        from routes.ai_diagnostics import _family_from_id

        assert _family_from_id("gpt-5.4-mini") == "openai"
        assert _family_from_id("o4-mini") == "openai"
        assert _family_from_id("anthropic/claude-sonnet-4.5") == "anthropic"
        assert _family_from_id("google/gemini-2.5-pro") == "google"
        assert _family_from_id("llama3.3") == "meta"
        assert _family_from_id("qwen2.5-coder") == "qwen"
        assert _family_from_id("deepseek-r1") == "deepseek"
        assert _family_from_id("codestral") == "mistral"
        assert _family_from_id("gemma3") == "google"
        assert _family_from_id("phi4") == "microsoft"
        assert _family_from_id("something-unknown") == "other"
