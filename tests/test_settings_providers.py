"""Provider-specific settings: base_url, credential validation, debug round-trip.

Covers the recent UX work where:
  - The SPA can submit a per-provider base_url (Ollama defaults to localhost,
    OpenAI / OpenRouter can override for proxies/self-hosted endpoints)
  - Saving OpenAI/OpenRouter without an API key is rejected with a structured
    ValidationError (so the SPA can show a useful message instead of letting
    the user fail later when the LLM call goes out)
  - load_settings() returns the effective base_url for the current provider
  - debug round-trips correctly through the repository + service layers
"""

from __future__ import annotations

import pathlib

import pytest

from src.application.exceptions import ValidationError
from src.application.models import SaveSettingsRequest
from src.application.services import SettingsService
from src.infrastructure.settings_repository import (
    DEFAULT_BASE_URLS,
    EnvSettingsRepository,
)


# ── Fixtures ────────────────────────────────────────────────────────────────


@pytest.fixture
def repo(tmp_path: pathlib.Path) -> EnvSettingsRepository:
    return EnvSettingsRepository(
        env_path=str(tmp_path / ".env"),
        default_model="llama3.2",
        settings_path=str(tmp_path / "data" / "settings.json"),
    )


@pytest.fixture
def service(repo: EnvSettingsRepository) -> SettingsService:
    return SettingsService(repository=repo)


# ── EnvSettingsRepository: base URL persistence ────────────────────────────


class TestBaseUrlPersistence:
    def test_default_base_url_when_nothing_saved(self, repo):
        loaded = repo.load()
        assert loaded["AI_PROVIDER"] == "ollama"
        assert loaded["ACTIVE_BASE_URL"] == DEFAULT_BASE_URLS["ollama"]

    def test_save_custom_ollama_base_url_persists_in_env(self, repo, tmp_path):
        repo.save(provider="ollama", base_url="http://192.168.1.10:11434/v1/")
        env = (tmp_path / ".env").read_text()
        assert "OLLAMA_BASE_URL=http://192.168.1.10:11434/v1/" in env

        loaded = repo.load()
        assert loaded["ACTIVE_BASE_URL"] == "http://192.168.1.10:11434/v1/"
        assert loaded["OLLAMA_BASE_URL"] == "http://192.168.1.10:11434/v1/"

    def test_each_provider_keeps_its_own_base_url(self, repo):
        # Save base URLs for two providers separately.
        repo.save(provider="ollama", base_url="http://localhost:9999/v1/")
        repo.save(provider="openai", api_key="sk-test", base_url="https://proxy.example/v1")

        # Switching back to ollama still shows the ollama base url, not the openai one.
        repo.save(provider="ollama")
        loaded = repo.load()
        assert loaded["ACTIVE_BASE_URL"] == "http://localhost:9999/v1/"
        assert loaded["OPENAI_BASE_URL"] == "https://proxy.example/v1"  # still on file

    def test_save_without_base_url_leaves_existing_value_alone(self, repo):
        repo.save(provider="ollama", base_url="http://custom:11434/v1/")
        repo.save(model="llama3.2")  # no base_url passed
        assert repo.load()["ACTIVE_BASE_URL"] == "http://custom:11434/v1/"


# ── SettingsService: validation ────────────────────────────────────────────


class TestCredentialValidation:
    def test_openai_without_key_raises(self, service):
        with pytest.raises(ValidationError) as ei:
            service.save_settings(SaveSettingsRequest(provider="openai", model="gpt-5.4-mini"))
        assert "openai" in str(ei.value).lower()
        assert "api key" in str(ei.value).lower()

    def test_openrouter_without_key_raises(self, service):
        with pytest.raises(ValidationError) as ei:
            service.save_settings(SaveSettingsRequest(provider="openrouter", model="gpt-5.4-mini"))
        assert "openrouter" in str(ei.value).lower()

    def test_openai_passes_if_key_already_on_file(self, service):
        # First save with a key …
        service.save_settings(SaveSettingsRequest(provider="openai", api_key="sk-test"))
        # … then a subsequent save with no new key (e.g. changing only the model) is fine.
        result = service.save_settings(SaveSettingsRequest(provider="openai", model="gpt-5.4"))
        assert result.saved is True
        assert result.openai_api_key_set is True

    def test_ollama_never_requires_an_api_key(self, service):
        result = service.save_settings(SaveSettingsRequest(provider="ollama", model="llama3.2"))
        assert result.saved is True
        assert result.api_key_set is True  # ollama treats "no key needed" as set

    def test_invalid_base_url_scheme_rejected(self, service):
        with pytest.raises(ValidationError) as ei:
            service.save_settings(SaveSettingsRequest(provider="ollama", base_url="not-a-url"))
        assert "http" in str(ei.value).lower()


# ── SettingsService: debug + base_url propagation ──────────────────────────


class TestDebugAndBaseUrlPropagation:
    def test_debug_round_trips(self, service):
        # Default — debug is off
        assert service.load_settings().debug is False
        # Save with debug on
        result = service.save_settings(SaveSettingsRequest(provider="ollama", debug=True))
        assert result.debug is True
        # Reload — debug still on
        assert service.load_settings().debug is True
        # Toggle off
        service.save_settings(SaveSettingsRequest(provider="ollama", debug=False))
        assert service.load_settings().debug is False

    def test_load_returns_effective_base_url(self, service):
        service.save_settings(SaveSettingsRequest(provider="ollama", base_url="http://remote-ollama:11434/v1/"))
        result = service.load_settings()
        assert result.base_url == "http://remote-ollama:11434/v1/"
        assert result.provider == "ollama"

    def test_provider_switch_updates_active_base_url(self, service):
        service.save_settings(SaveSettingsRequest(provider="ollama", base_url="http://ollama-host:11434/v1/"))
        service.save_settings(SaveSettingsRequest(provider="openai", api_key="sk-test"))
        # OpenAI without an explicit base_url defaults to empty (openai SDK uses its own default).
        result = service.load_settings()
        assert result.provider == "openai"
        assert result.base_url == DEFAULT_BASE_URLS["openai"]


# ── /api/desktop/settings: end-to-end round trip ───────────────────────────


def test_settings_route_round_trip_persists_provider_credentials(tmp_path, monkeypatch):
    """Exercises the actual desktop_settings_save → load_settings chain."""
    import flask
    from routes.desktop import desktop_bp
    from routes._security import csrf_guard
    from routes._errors import register_error_handlers

    repo = EnvSettingsRepository(
        env_path=str(tmp_path / ".env"),
        default_model="llama3.2",
        settings_path=str(tmp_path / "data" / "settings.json"),
    )

    class _Stub:
        @property
        def settings(self):
            return SettingsService(repository=repo)

    app = flask.Flask(__name__)
    app.before_request(csrf_guard)
    register_error_handlers(app)
    app.register_blueprint(desktop_bp)

    import routes.desktop as d

    monkeypatch.setattr(d, "get_container", lambda: _Stub())
    monkeypatch.setattr(d, "reset_container", lambda: None)
    monkeypatch.setattr(d, "_container_for_root", lambda root: _Stub())

    client = app.test_client()

    # 1. Save OpenAI without key → 400 with VALIDATION code
    r = client.post("/api/desktop/settings", json={"provider": "openai", "model": "gpt-5.4"})
    assert r.status_code == 400, r.get_json()
    body = r.get_json()
    assert body["code"] == "VALIDATION"
    assert "api key" in body["error"].lower()

    # 2. Save with key → 200 + base_url defaults to empty for OpenAI
    r2 = client.post(
        "/api/desktop/settings",
        json={
            "provider": "openai",
            "api_key": "sk-test",
            "model": "gpt-5.4",
        },
    )
    assert r2.status_code == 200, r2.get_json()
    saved = r2.get_json()
    assert saved["ok"] is True
    assert saved["openai_api_key_set"] is True

    # 3. Reload — settings come back with the persisted provider
    r3 = client.get("/api/desktop/settings")
    loaded = r3.get_json()
    assert loaded["provider"] == "openai"
    assert loaded["openai_api_key_set"] is True

    # 4. Switch to Ollama with custom base URL
    r4 = client.post(
        "/api/desktop/settings",
        json={
            "provider": "ollama",
            "base_url": "http://my-server:11434/v1/",
        },
    )
    assert r4.status_code == 200, r4.get_json()
    assert r4.get_json()["base_url"] == "http://my-server:11434/v1/"

    # 5. Invalid base_url → 400
    r5 = client.post(
        "/api/desktop/settings",
        json={
            "provider": "ollama",
            "base_url": "ftp://bad",
        },
    )
    assert r5.status_code == 400
    assert r5.get_json()["code"] == "VALIDATION"
