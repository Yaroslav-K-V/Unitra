"""Human-friendly error responses, debug-mode awareness, and Flask handlers.

Goal: instead of returning bare ``{"error": "ValidationError"}``, return a
structured payload the SPA can render with both a *what happened* line and a
*what to do* hint.  In debug mode (``UNITRA_DEBUG=1`` env or
``settings.debug=True``), also attach the full traceback + technical details so
power users can diagnose without reading server logs.

Shape::

    {
        "error":   "Source file is empty.",        # one-line, plain language
        "action":  "Open a different .py file.",   # actionable next step
        "code":    "EMPTY_SOURCE",                 # stable machine code
        "details": {...}                           # only in debug mode
    }
"""

from __future__ import annotations

import logging
import os
import traceback
from typing import Any, Dict, Optional

from flask import jsonify

log = logging.getLogger(__name__)

# Debug-mode toggle: env var wins, settings override at runtime.
# Read once on import; tests / settings can override via set_debug_mode().
_debug_mode = os.getenv("UNITRA_DEBUG", "").lower() in ("1", "true", "yes", "on")


def set_debug_mode(enabled: bool) -> None:
    """Toggle debug mode at runtime (from settings save handler)."""
    global _debug_mode
    _debug_mode = bool(enabled)
    log.info("debug mode %s", "ENABLED" if enabled else "disabled")


def is_debug_mode() -> bool:
    return _debug_mode


# ── Error code catalogue ────────────────────────────────────────────────────
# Stable codes so the SPA can match-and-react.  Keep messages short.

ERRORS = {
    "EMPTY_SOURCE": ("Source code is empty.", "Paste code or open a .py file."),
    "INVALID_PYTHON": ("Source isn't valid Python.", "Check for syntax errors near the highlighted line."),
    "NO_FUNCTIONS_FOUND": (
        "No functions or classes found to test.",
        "Add at least one function or class to the source.",
    ),
    "PATH_NOT_FOUND": ("That path doesn't exist on this machine.", "Pick a different file or folder."),
    "PATH_FORBIDDEN": ("That location is protected.", "Choose a file inside your project, not a system folder."),
    "WORKSPACE_INVALID": ("Workspace folder isn't initialised.", "Run `unitra workspace init --root <path>` first."),
    "AI_UNAVAILABLE": ("AI backend is unreachable.", "Check Settings → Test connection, or verify Ollama is running."),
    "AI_RATE_LIMIT": (
        "AI provider rate-limited the request.",
        "Wait a moment and try again, or switch to a local model.",
    ),
    "AI_TIMEOUT": ("AI request timed out.", "Try a shorter snippet or a faster model."),
    "AI_AUTH": ("AI provider rejected the credentials.", "Check the API key in Settings."),
    "AI_INVALID_REQUEST": (
        "AI provider rejected the request.",
        "Verify the selected model exists for this provider.",
    ),
    "AI_INVALID_OUTPUT": (
        "AI returned output that isn't valid Python.",
        "Try again — the AST scaffold has been shown as a fallback.",
    ),
    "PAYLOAD_TOO_LARGE": ("Request is too large.", "Reduce the input size and retry."),
    "DEPENDENCY_MISSING": ("A required tool is missing.", "Run `unitra doctor` for diagnostics."),
    "VALIDATION": ("The request couldn't be processed.", "Check the input and try again."),
    "INTERNAL": ("Something went wrong on the server.", "Check the logs or enable Debug mode in Settings."),
}


def error_response(
    code: str,
    *,
    status: int = 400,
    message: Optional[str] = None,
    action: Optional[str] = None,
    details: Optional[Dict[str, Any]] = None,
    exc: Optional[BaseException] = None,
):
    """Build a structured JSON error response.

    Args:
        code:    one of the keys in ERRORS (or a custom string)
        status:  HTTP status (default 400)
        message: override the catalogue message
        action:  override the catalogue action hint
        details: extra technical info (always included only in debug mode)
        exc:     pass an exception to auto-attach a traceback in debug mode
    """
    catalogue_msg, catalogue_action = ERRORS.get(code, (code, ""))
    payload: Dict[str, Any] = {
        "error": message or catalogue_msg,
        "action": action or catalogue_action,
        "code": code,
    }
    if _debug_mode:
        debug_block: Dict[str, Any] = dict(details or {})
        if exc is not None:
            debug_block["traceback"] = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
            debug_block["exception_type"] = type(exc).__name__
        if debug_block:
            payload["details"] = debug_block
    elif exc is not None:
        # Even in non-debug, log the exception so it isn't swallowed silently.
        log.warning("%s [%s]: %s", code, type(exc).__name__, exc)
    return jsonify(payload), status


# ── App-level error handlers ────────────────────────────────────────────────
# Register these once via register_error_handlers(app) so unhandled domain
# exceptions surface as structured errors instead of generic 500s.


def register_error_handlers(app) -> None:
    """Attach catch-all handlers for our domain exceptions.

    Routes can still wrap their own try/except for fine-grained codes, but any
    ValidationError / DependencyError / AiCallError that escapes a handler will
    get a properly-shaped response automatically.
    """
    # Local imports — defer to avoid import cycles on app boot.
    from src.application.exceptions import ValidationError, DependencyError

    try:
        from agent.main import AiCallError
    except ImportError:  # pragma: no cover - agent module may be importable without full env
        AiCallError = None

    @app.errorhandler(ValidationError)
    def _on_validation(exc):
        return error_response("VALIDATION", message=str(exc), exc=exc)

    @app.errorhandler(DependencyError)
    def _on_dependency(exc):
        return error_response("DEPENDENCY_MISSING", message=str(exc), status=503, exc=exc)

    if AiCallError is not None:

        @app.errorhandler(AiCallError)
        def _on_ai_failure(exc):
            # AiCallError carries a stable .code — map it to the right HTTP status.
            status = {
                "AI_RATE_LIMIT": 429,
                "AI_TIMEOUT": 408,
                "AI_AUTH": 401,
                "AI_INVALID_REQUEST": 400,
            }.get(exc.code, 503)
            return error_response(exc.code, message=str(exc), status=status, exc=exc)

    @app.errorhandler(TimeoutError)
    def _on_timeout(exc):
        # Subprocess + workspace timeouts bubble up as builtin TimeoutError.
        # Map to 408 with a stable code the SPA can react to.
        return error_response(
            "AI_TIMEOUT",
            message=str(exc) or "Operation timed out.",
            action="Try again with a shorter task or a faster model.",
            status=408,
            exc=exc,
        )
