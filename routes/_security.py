"""CSRF/Origin guard for Flask routes.

State-changing requests must either omit Origin/Referer (native callers like
CLI / pywebview-internal) or send a loopback host. Anything else gets 403.
"""

from __future__ import annotations

import logging
from urllib.parse import urlparse

from flask import jsonify, request

log = logging.getLogger(__name__)

_ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1"}
_STATE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def is_local_origin(origin: str) -> bool:
    if not origin:
        return False
    try:
        parsed = urlparse(origin)
    except ValueError:
        return False
    return parsed.hostname in _ALLOWED_HOSTS


def csrf_guard():
    if request.method not in _STATE_METHODS:
        return None
    origin = request.headers.get("Origin") or request.headers.get("Referer")
    if not origin:
        return None
    if is_local_origin(origin):
        return None
    log.warning("blocked cross-origin %s %s from Origin=%r", request.method, request.path, origin)
    # Structured error shape: error / action / code.  Kept as a plain jsonify
    # (not error_response) to avoid the import cycle: app.py → register_error_handlers
    # → AiCallError → agent.main → src/* — all before before_request handlers wire up.
    return jsonify(
        {
            "error": "Cross-origin request rejected.",
            "action": "Only requests from the local app are allowed.",
            "code": "CSRF_REJECTED",
        }
    ), 403
