"""Smoke tests for routes/_observability.py — request IDs + structured log."""

from __future__ import annotations

import logging

import flask

from routes._observability import log_event, register_observability


def _build_app():
    app = flask.Flask(__name__)
    register_observability(app)

    @app.route("/echo")
    def echo():
        from flask import g

        return {"rid": getattr(g, "request_id", None)}

    return app


def test_request_id_minted_when_missing():
    client = _build_app().test_client()
    r = client.get("/echo")
    body = r.get_json()
    assert body["rid"]
    assert len(body["rid"]) == 12  # secrets.token_hex(6)
    # And echoed back in the response header
    assert r.headers.get("X-Request-ID") == body["rid"]


def test_request_id_preserved_when_caller_supplies_safe_value():
    client = _build_app().test_client()
    r = client.get("/echo", headers={"X-Request-ID": "abc-def-123"})
    body = r.get_json()
    assert body["rid"] == "abc-def-123"
    assert r.headers["X-Request-ID"] == "abc-def-123"


def test_request_id_rejected_when_unsafe():
    client = _build_app().test_client()
    # Has special characters → fall through to mint a new ID
    r = client.get("/echo", headers={"X-Request-ID": "<script>"})
    body = r.get_json()
    assert body["rid"] != "<script>"
    assert len(body["rid"]) == 12


def test_log_event_emits_grep_friendly_line(caplog):
    caplog.set_level(logging.INFO, logger="unitra")
    log_event("ai_request", provider="ollama", model="llama3.2", ms=1234)
    line = caplog.text
    assert "event=ai_request" in line
    assert "provider=ollama" in line
    assert "model=llama3.2" in line
    assert "ms=1234" in line


def test_log_event_includes_request_id_when_in_context(caplog):
    caplog.set_level(logging.INFO, logger="unitra")
    app = _build_app()

    @app.route("/log-something")
    def emit():
        log_event("inside_request", thing="ok")
        return {"ok": True}

    client = app.test_client()
    client.get("/log-something", headers={"X-Request-ID": "trace42"})
    assert "rid=trace42" in caplog.text
    assert "event=inside_request" in caplog.text


def test_log_event_quotes_values_with_spaces(caplog):
    caplog.set_level(logging.INFO, logger="unitra")
    log_event("note", msg="hello world", k="ok")
    # Spaces must be quoted so a parser can split on space safely.
    assert "msg='hello world'" in caplog.text
    assert "k=ok" in caplog.text
