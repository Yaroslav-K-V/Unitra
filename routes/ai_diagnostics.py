"""Cheap, fast diagnostic endpoints that hit the AI provider's metadata APIs.

These exist so the SPA Settings page can:

  1. /api/ai/test-connection — verify the configured provider + key actually
     work, in ~100 ms, without making a full LLM call (which previously
     cost real money + token-context noise on every click).

  2. /api/ai/models — pull the *live* model catalogue from the provider so
     the picker autocompletes with whatever's actually available right now,
     instead of relying on a hardcoded list in the SPA that goes stale
     between provider releases.

Both endpoints hit the standard OpenAI-compatible `/models` route — Ollama,
OpenAI, and OpenRouter all expose it.  No LangChain, just urllib.
"""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.error
import urllib.request
from typing import Optional, Tuple

from flask import Blueprint, jsonify, request

from routes._errors import error_response
from routes._limiter import limiter
from routes._observability import log_event
from src.infrastructure.settings_repository import DEFAULT_BASE_URLS

log = logging.getLogger(__name__)
ai_diagnostics_bp = Blueprint("ai_diagnostics", __name__)


# ── Provider config resolution ────────────────────────────────────────────


def _resolve_base_url(provider: str, override: str) -> str:
    """Pick the URL to hit: explicit override → .env override → default."""
    if override:
        return override.rstrip("/")
    env_key = {
        "ollama": "OLLAMA_BASE_URL",
        "openai": "OPENAI_BASE_URL",
        "openrouter": "OPENROUTER_BASE_URL",
    }.get(provider, "")
    return (os.environ.get(env_key) or DEFAULT_BASE_URLS.get(provider, "")).rstrip("/")


def _resolve_api_key(provider: str, override: str) -> str:
    """Caller's override > .env value > empty."""
    if override:
        return override
    env_key = {
        "ollama": "OLLAMA_API_KEY",
        "openai": "OPENAI_API_KEY",
        "openrouter": "OPENROUTER_API_KEY",
    }.get(provider, "")
    return os.environ.get(env_key, "") or os.environ.get("API_KEY", "")


def _provider_default_url(provider: str) -> str:
    """Return a sensible default base URL for diagnostic pings when none is configured."""
    if provider == "openai":
        return "https://api.openai.com/v1"
    return DEFAULT_BASE_URLS.get(provider, "")


# ── HTTP helper (urllib, with timeout + structured failure mapping) ───────


def _http_get_json(url: str, api_key: str, timeout: float = 5.0) -> Tuple[Optional[dict], Optional[Exception]]:
    """Return (json, None) on success or (None, exc) on failure.

    Adds Bearer auth if api_key is non-empty.  Ollama accepts requests
    without a key — we still send a placeholder if one is configured so
    proxied setups (with auth on top of Ollama) keep working.
    """
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    if api_key:
        req.add_header("Authorization", f"Bearer {api_key}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:  # nosec B310 — user-configured AI URL, response capped below
            raw = response.read(64 * 1024)  # 64 KB cap protects against huge replies
        return json.loads(raw.decode("utf-8", errors="replace")), None
    except urllib.error.HTTPError as exc:
        return None, exc
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        return None, exc


# ── /api/ai/test-connection ───────────────────────────────────────────────


@ai_diagnostics_bp.route("/api/ai/test-connection", methods=["POST"])
@limiter.limit("30 per minute")
def test_connection():
    """Ping the provider's /models endpoint and report status.

    Request body (all optional — falls back to saved settings):
      { provider, api_key, base_url }

    Response (always 200 — status is in payload, not HTTP code):
      { status: 'ok'|'auth_failed'|'unreachable'|'misconfigured',
        ms, provider, base_url, models_count?, error?, action? }
    """
    body = request.get_json(silent=True) or {}
    provider = (body.get("provider") or "ollama").strip().lower()
    if provider not in ("ollama", "openai", "openrouter"):
        return error_response(
            "VALIDATION",
            message=f"Unknown provider: {provider!r}.",
            action="Use one of: ollama, openai, openrouter.",
        )

    base_url = _resolve_base_url(provider, (body.get("base_url") or "").strip()) or _provider_default_url(provider)
    api_key = _resolve_api_key(provider, (body.get("api_key") or "").strip())

    if not base_url:
        return jsonify(
            {
                "status": "misconfigured",
                "provider": provider,
                "base_url": "",
                "error": "No base URL configured.",
                "action": f"Set the {provider} base URL in Settings or in .env.",
            }
        )
    if provider in ("openai", "openrouter") and not api_key:
        return jsonify(
            {
                "status": "misconfigured",
                "provider": provider,
                "base_url": base_url,
                "error": f"{provider.title()} requires an API key.",
                "action": "Paste a key in Settings → API key.",
            }
        )

    url = base_url + "/models"
    t0 = time.monotonic()
    data, exc = _http_get_json(url, api_key, timeout=5.0)
    ms = int((time.monotonic() - t0) * 1000)

    if exc is None and isinstance(data, dict):
        # OpenAI shape: {data: [{id: 'gpt-5.4', ...}, ...]}
        # Ollama shape: {data: [...]}  (OpenAI-compatible endpoint)
        count = len(data.get("data") or [])
        log_event("ai_test_connection_ok", provider=provider, base_url=base_url, ms=ms, models=count)
        return jsonify(
            {
                "status": "ok",
                "provider": provider,
                "base_url": base_url,
                "ms": ms,
                "models_count": count,
            }
        )

    status_code = getattr(exc, "code", None)
    # Classify the failure so the SPA can render a precise hint.
    if status_code in (401, 403):
        status, msg, action = "auth_failed", "API key was rejected.", "Check the key in Settings or .env."
    elif status_code == 404:
        status, msg, action = (
            "misconfigured",
            "URL doesn't expose /models.",
            "Verify the base URL ends with /v1 (or equivalent).",
        )
    else:
        status, msg, action = (
            "unreachable",
            str(exc) or "Connection failed.",
            (f"Verify {provider} is running and reachable at {base_url}."),
        )

    log_event(
        "ai_test_connection_fail",
        provider=provider,
        base_url=base_url,
        ms=ms,
        status=status,
        error_type=type(exc).__name__ if exc else "unknown",
    )
    return jsonify(
        {
            "status": status,
            "provider": provider,
            "base_url": base_url,
            "ms": ms,
            "error": msg,
            "action": action,
        }
    )


# ── /api/ai/models — cached model catalogue ───────────────────────────────

# In-memory cache: provider → (expires_ts, payload).  1-hour TTL.  Cleared
# when settings change (the route reads from env, so a key/url change is
# reflected on next call regardless).
_MODELS_CACHE: dict = {}
_MODELS_TTL = 60 * 60  # 1 hour


@ai_diagnostics_bp.route("/api/ai/models", methods=["GET"])
@limiter.limit("60 per minute")
def list_models():
    """Return the model catalogue for the requested provider.

    Query: ?provider=ollama (default = ollama) &fresh=1 to bypass the cache.

    Response:
      { provider, base_url, models: [{id, name, family?}], cached: bool,
        ms, source: 'provider'|'cache'|'fallback', fallback_reason? }
    """
    provider = (request.args.get("provider") or "ollama").strip().lower()
    fresh = request.args.get("fresh") in ("1", "true", "yes")
    if provider not in ("ollama", "openai", "openrouter"):
        return error_response(
            "VALIDATION",
            message=f"Unknown provider: {provider!r}.",
            action="Use one of: ollama, openai, openrouter.",
        )

    now = time.time()
    if not fresh:
        cached = _MODELS_CACHE.get(provider)
        if cached and cached[0] > now:
            payload = dict(cached[1])
            payload["cached"] = True
            payload["source"] = "cache"
            return jsonify(payload)

    base_url = _resolve_base_url(provider, "") or _provider_default_url(provider)
    api_key = _resolve_api_key(provider, "")

    payload = {
        "provider": provider,
        "base_url": base_url,
        "cached": False,
        "source": "provider",
    }

    if not base_url or (provider in ("openai", "openrouter") and not api_key):
        # Don't bother hitting a network: return empty so the SPA falls back
        # to its built-in PROVIDERS list.
        payload.update(
            {
                "models": [],
                "source": "fallback",
                "fallback_reason": "missing_credentials",
                "ms": 0,
            }
        )
        return jsonify(payload)

    t0 = time.monotonic()
    data, exc = _http_get_json(base_url.rstrip("/") + "/models", api_key, timeout=5.0)
    ms = int((time.monotonic() - t0) * 1000)
    payload["ms"] = ms

    if exc is not None or not isinstance(data, dict):
        log_event(
            "ai_models_fetch_fail",
            provider=provider,
            base_url=base_url,
            ms=ms,
            error_type=type(exc).__name__ if exc else "unknown",
        )
        payload.update(
            {
                "models": [],
                "source": "fallback",
                "fallback_reason": str(exc) or "fetch_failed",
            }
        )
        return jsonify(payload)

    items = data.get("data") or []
    models = []
    for item in items:
        if not isinstance(item, dict):
            continue
        mid = item.get("id") or item.get("name")
        if not mid:
            continue
        models.append(
            {
                "id": mid,
                "name": mid,
                "family": _family_from_id(mid),
            }
        )
    payload["models"] = sorted(models, key=lambda m: m["id"])
    _MODELS_CACHE[provider] = (now + _MODELS_TTL, dict(payload))
    log_event("ai_models_fetch_ok", provider=provider, count=len(models), ms=ms)
    return jsonify(payload)


def _family_from_id(model_id: str) -> str:
    """Coarse family tag used by the SPA to group long lists in the datalist."""
    mid = model_id.lower()
    if mid.startswith("gpt-") or mid.startswith("o4") or mid.startswith("o3"):
        return "openai"
    if "claude" in mid:
        return "anthropic"
    if "gemini" in mid:
        return "google"
    if "llama" in mid:
        return "meta"
    if "qwen" in mid:
        return "qwen"
    if "deepseek" in mid:
        return "deepseek"
    if "mistral" in mid or "codestral" in mid:
        return "mistral"
    if "gemma" in mid:
        return "google"
    if "phi" in mid:
        return "microsoft"
    return "other"
