"""Tests for /api/onboarding/{status,complete,reset}."""

from __future__ import annotations

import json
import pathlib

import flask
import pytest

from routes._errors import register_error_handlers
from routes._security import csrf_guard
from routes.onboarding import onboarding_bp


@pytest.fixture
def app(tmp_path):
    a = flask.Flask(__name__, root_path=str(tmp_path))
    a.before_request(csrf_guard)
    register_error_handlers(a)
    a.register_blueprint(onboarding_bp)
    return a


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def data_dir(app):
    p = pathlib.Path(app.root_path) / "data"
    p.mkdir(exist_ok=True, parents=True)
    return p


def _set_env(app, **values):
    env_path = pathlib.Path(app.root_path) / ".env"
    env_path.write_text("\n".join(f"{k}={v}" for k, v in values.items()))


def _set_recent(data_dir, items):
    (data_dir / "recent.json").write_text(json.dumps({"items": items}))


def _set_settings(data_dir, **values):
    (data_dir / "settings.json").write_text(json.dumps(values))


# ── /api/onboarding/status ─────────────────────────────────────────────────


class TestStatus:
    def test_fresh_install_shows_wizard(self, app, client):
        r = client.get("/api/onboarding/status")
        body = r.get_json()
        assert r.status_code == 200
        assert body["acknowledged"] is False
        assert body["should_show"] is True
        # Defaults to ollama provider (no key needed) → ai_provider step is done,
        # but test_connection + open_workspace are pending.
        assert body["pending_count"] >= 1
        ids = [s["id"] for s in body["steps"]]
        assert ids == ["ai_provider", "test_connection", "open_workspace"]

    def test_ollama_default_marks_ai_provider_done(self, app, client):
        body = client.get("/api/onboarding/status").get_json()
        ai_step = next(s for s in body["steps"] if s["id"] == "ai_provider")
        assert ai_step["done"] is True

    def test_openai_without_key_marks_ai_provider_pending(self, app, client):
        _set_env(app, AI_PROVIDER="openai")
        body = client.get("/api/onboarding/status").get_json()
        ai_step = next(s for s in body["steps"] if s["id"] == "ai_provider")
        assert ai_step["done"] is False
        assert "openai" in ai_step["hint"].lower()

    def test_openai_with_key_marks_ai_provider_done(self, app, client):
        _set_env(app, AI_PROVIDER="openai", OPENAI_API_KEY="sk-test")
        body = client.get("/api/onboarding/status").get_json()
        ai_step = next(s for s in body["steps"] if s["id"] == "ai_provider")
        assert ai_step["done"] is True

    def test_workspace_step_done_when_recent_present(self, app, client, data_dir):
        _set_recent(data_dir, [{"path": "/home/u/proj"}])
        body = client.get("/api/onboarding/status").get_json()
        ws_step = next(s for s in body["steps"] if s["id"] == "open_workspace")
        assert ws_step["done"] is True

    def test_provider_from_settings_json_overrides_env(self, app, client, data_dir):
        # The UI persists the selected provider to settings.json, not .env.
        # A stale .env (AI_PROVIDER=ollama) must not mask an openai selection
        # that has no key on file.
        _set_env(app, AI_PROVIDER="ollama")
        _set_settings(data_dir, provider="openai")
        body = client.get("/api/onboarding/status").get_json()
        ai_step = next(s for s in body["steps"] if s["id"] == "ai_provider")
        assert ai_step["done"] is False
        assert "openai" in ai_step["hint"].lower()

    def test_complete_true_when_server_steps_done(self, app, client, data_dir):
        # ollama default (ai_provider done) + a recent workspace (open_workspace
        # done). The client-tracked test_connection step must NOT keep the
        # server from reporting complete.
        _set_recent(data_dir, [{"path": "/home/u/proj"}])
        body = client.get("/api/onboarding/status").get_json()
        assert body["complete"] is True
        assert body["pending_count"] == 0
        test_step = next(s for s in body["steps"] if s["id"] == "test_connection")
        assert test_step["client_tracked"] is True

    def test_wizard_hidden_after_acknowledgement(self, app, client):
        client.post("/api/onboarding/complete", json={"acknowledged": True})
        body = client.get("/api/onboarding/status").get_json()
        assert body["acknowledged"] is True
        assert body["should_show"] is False


# ── /api/onboarding/complete ───────────────────────────────────────────────


class TestComplete:
    def test_marks_acknowledged_and_persists(self, app, client, data_dir):
        r = client.post("/api/onboarding/complete", json={})
        assert r.get_json()["ok"] is True
        assert r.get_json()["acknowledged"] is True
        # File on disk reflects it
        saved = json.loads((data_dir / "onboarding.json").read_text())
        assert saved["acknowledged"] is True
        assert "completed_at" in saved

    def test_can_unack(self, app, client, data_dir):
        client.post("/api/onboarding/complete", json={"acknowledged": True})
        client.post("/api/onboarding/complete", json={"acknowledged": False})
        assert json.loads((data_dir / "onboarding.json").read_text())["acknowledged"] is False

    def test_idempotent(self, app, client):
        r1 = client.post("/api/onboarding/complete", json={}).get_json()
        r2 = client.post("/api/onboarding/complete", json={}).get_json()
        assert r1 == {k: v for k, v in r2.items() if k in r1}  # both ok


# ── /api/onboarding/reset ──────────────────────────────────────────────────


class TestReset:
    def test_clears_acknowledgement(self, app, client, data_dir):
        client.post("/api/onboarding/complete", json={})
        client.post("/api/onboarding/reset")
        body = client.get("/api/onboarding/status").get_json()
        assert body["acknowledged"] is False
        assert body["should_show"] is True
