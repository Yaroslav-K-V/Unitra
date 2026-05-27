"""First-run onboarding status endpoint.

The SPA shows a welcome wizard when this endpoint reports `complete: false`.
A run is considered onboarded once the user has either:
  - configured an AI provider with valid credentials (or chosen local Ollama
    which doesn't need a key), AND
  - acknowledged onboarding explicitly (POST /api/onboarding/complete).

Step gating:
  1. ai_configured   — at least one provider has a key OR is ollama
  2. ai_reachable    — last test-connection succeeded (best-effort)
  3. workspace_set   — at least one recent workspace root saved

The wizard reads `steps[]` and walks the user through whichever are pending.
Dismissing the wizard sets `acknowledged: true`, after which it never auto-
shows again (the user can still re-open it from Settings → Help).
"""

from __future__ import annotations

import json
import logging
import pathlib

from flask import Blueprint, current_app, jsonify, request

from routes._errors import error_response
from routes._observability import log_event

log = logging.getLogger(__name__)
onboarding_bp = Blueprint("onboarding", __name__)


def _state_path() -> pathlib.Path:
    """File holds {acknowledged: bool, completed_at: int}.  Lives next to settings."""
    return pathlib.Path(current_app.root_path) / "data" / "onboarding.json"


def _read_state() -> dict:
    p = _state_path()
    if not p.exists():
        return {"acknowledged": False}
    try:
        with p.open("r", encoding="utf-8") as f:
            return json.load(f) or {"acknowledged": False}
    except (OSError, json.JSONDecodeError):
        return {"acknowledged": False}


def _write_state(state: dict) -> None:
    p = _state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)


def _ai_configured() -> tuple[bool, str]:
    """Look at the .env (read by SettingsService) to see whether *any* provider
    is set up.  Returns (configured, hint)."""
    env_path = pathlib.Path(current_app.root_path) / ".env"
    env = {}
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.startswith("#"):
                k, _, v = line.partition("=")
                env[k.strip()] = v.strip()
    provider = (env.get("AI_PROVIDER") or "ollama").strip().lower()
    if provider == "ollama":
        return True, "Local Ollama needs no key."
    if provider == "openai" and (env.get("OPENAI_API_KEY") or env.get("API_KEY")):
        return True, "OpenAI key on file."
    if provider == "openrouter" and env.get("OPENROUTER_API_KEY"):
        return True, "OpenRouter key on file."
    return False, f"No credentials for provider {provider!r}."


def _workspace_set() -> tuple[bool, str]:
    """A workspace counts as 'set' if any recent.json entry exists."""
    recent_path = pathlib.Path(current_app.root_path) / "data" / "recent.json"
    if not recent_path.exists():
        return False, "No workspace has been opened yet."
    try:
        items = json.loads(recent_path.read_text("utf-8")).get("items") or []
        if items:
            return True, f"{len(items)} recent workspace(s)."
    except (OSError, json.JSONDecodeError):
        pass
    return False, "No workspace has been opened yet."


@onboarding_bp.route("/api/onboarding/status", methods=["GET"])
def onboarding_status():
    """Report whether the welcome wizard should appear, and which steps remain."""
    state = _read_state()
    acknowledged = bool(state.get("acknowledged", False))

    ai_ok, ai_hint = _ai_configured()
    ws_ok, ws_hint = _workspace_set()
    steps = [
        {
            "id": "ai_provider",
            "title": "Pick an AI provider",
            "description": "Local Ollama is the simplest start — no API key needed.",
            "done": ai_ok,
            "hint": ai_hint,
        },
        {
            "id": "test_connection",
            "title": "Test the connection",
            "description": "Verify the provider's /models endpoint responds.",
            # We can't tell synchronously whether the last test passed without
            # storing state; the SPA marks this done after a successful ping.
            "done": False,
            "hint": "Click 'Test connection' in Settings.",
        },
        {
            "id": "open_workspace",
            "title": "Open a project",
            "description": "Point Unitra at a Python repo to start generating tests.",
            "done": ws_ok,
            "hint": ws_hint,
        },
    ]
    pending = [s for s in steps if not s["done"]]
    return jsonify(
        {
            "acknowledged": acknowledged,
            # Show the wizard unless the user has explicitly acked it AND there's
            # nothing actionable left.  This way new pending steps (e.g. user
            # cleared their .env) still surface a small banner instead of being
            # silently ignored.
            "should_show": (not acknowledged) and len(pending) > 0,
            "complete": len(pending) == 0,
            "steps": steps,
            "pending_count": len(pending),
        }
    )


@onboarding_bp.route("/api/onboarding/complete", methods=["POST"])
def onboarding_complete():
    """Mark the wizard as acknowledged.  Idempotent."""
    body = request.get_json(silent=True) or {}
    ack = bool(body.get("acknowledged", True))
    state = _read_state()
    state["acknowledged"] = ack
    if ack:
        import time

        state["completed_at"] = int(time.time() * 1000)
    try:
        _write_state(state)
    except OSError as exc:
        return error_response(
            "INTERNAL",
            status=500,
            message="Couldn't save onboarding state.",
            action="Check disk space / permissions on the data/ folder.",
            exc=exc,
        )
    log_event("onboarding_acknowledged", acknowledged=ack)
    return jsonify({"ok": True, "acknowledged": ack})


@onboarding_bp.route("/api/onboarding/reset", methods=["POST"])
def onboarding_reset():
    """Re-show the wizard on next status check.  Used by Settings → Help."""
    try:
        _write_state({"acknowledged": False})
    except OSError as exc:
        return error_response("INTERNAL", status=500, message="Couldn't reset onboarding state.", exc=exc)
    log_event("onboarding_reset")
    return jsonify({"ok": True})
