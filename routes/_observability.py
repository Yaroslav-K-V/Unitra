"""Request tracing + lightweight structured logging.

Two concerns wired here so other route modules just import + use them:

1. ``X-Request-ID`` middleware — every incoming request gets (or keeps) a
   short request ID stored on ``flask.g.request_id`` and echoed in the
   response headers.  Use it for correlation in logs and for user
   bug-reports ("here's the ID, please check what happened").

2. ``log_event(event, **kwargs)`` — a thin wrapper over ``logging`` that
   emits key=value pairs, including the request_id when in a request
   context.  Cheaper than introducing a full structlog dependency and easy
   to grep:  ``grep 'event=ai_request' app.log | grep 'rid=abc123'``.
"""

from __future__ import annotations

import logging
import secrets
from typing import Any

from flask import Flask, g, has_request_context, request

log = logging.getLogger("unitra")

_HEADER = "X-Request-ID"


def register_observability(app: Flask) -> None:
    """Attach the request-ID middleware to a Flask app."""

    @app.before_request
    def _assign_request_id():
        # Trust caller's ID if present + reasonable; otherwise mint one.
        incoming = request.headers.get(_HEADER, "").strip()
        if incoming and 4 <= len(incoming) <= 64 and incoming.replace("-", "").isalnum():
            g.request_id = incoming
        else:
            g.request_id = secrets.token_hex(6)  # 12 hex chars, plenty for local app

    @app.after_request
    def _echo_request_id(response):
        rid = getattr(g, "request_id", None)
        if rid:
            response.headers[_HEADER] = rid
        return response


def log_event(event: str, level: int = logging.INFO, **fields: Any) -> None:
    """Emit a structured log line.

    Format: ``event=<name> rid=<request_id?> key1=value1 key2=value2 ...``

    Values are repr'd if they contain spaces/quotes so the line stays
    grep-friendly. Pass JSON-encodable scalars where possible.
    """
    parts = [f"event={event}"]
    if has_request_context():
        rid = getattr(g, "request_id", None)
        if rid:
            parts.append(f"rid={rid}")
    for k, v in fields.items():
        if isinstance(v, str) and (" " in v or '"' in v or "=" in v):
            parts.append(f"{k}={v!r}")
        else:
            parts.append(f"{k}={v}")
    log.log(level, " ".join(parts))
