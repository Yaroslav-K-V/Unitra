"""Flow library persistence for the SPA.

The SPA holds a multi-flow library in localStorage. This blueprint mirrors it
to ``data/flows.json`` so flows survive a browser wipe and can be checked
into git for sharing. Local-only, capped at 50 flows.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from typing import Any, Dict

from flask import Blueprint, current_app, jsonify, request

from src.application.exceptions import ValidationError

log = logging.getLogger(__name__)
flow_library_bp = Blueprint("flow_library", __name__)

_CAP = 50
_LOCK = threading.Lock()


def _store_path() -> str:
    return os.path.join(current_app.root_path, "data", "flows.json")


def _read_library() -> Dict[str, Any]:
    path = _store_path()
    try:
        with open(path, "r", encoding="utf-8") as f:
            payload = json.load(f)
        if not isinstance(payload, dict):
            return {"flows": [], "activeId": None}
        flows = payload.get("flows") if isinstance(payload.get("flows"), list) else []
        return {"flows": flows, "activeId": payload.get("activeId")}
    except (OSError, json.JSONDecodeError):
        return {"flows": [], "activeId": None}


def _write_library(lib: Dict[str, Any]) -> None:
    path = _store_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    flows = (lib.get("flows") or [])[-_CAP:]
    payload = {"flows": flows, "activeId": lib.get("activeId"), "savedAt": int(time.time() * 1000)}
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    os.replace(tmp, path)


def _validate_size(payload: Any, max_bytes: int = 256_000) -> None:
    encoded = json.dumps(payload)
    if len(encoded) > max_bytes:
        raise ValidationError(f"payload too large ({len(encoded)} > {max_bytes} bytes)")


@flow_library_bp.route("/api/flows", methods=["GET"])
def list_flows():
    with _LOCK:
        return jsonify(_read_library())


@flow_library_bp.route("/api/flows", methods=["POST"])
def write_flows():
    from routes._errors import error_response

    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict) or "flows" not in body:
        return error_response(
            "VALIDATION",
            message="Request body must be an object with a 'flows' array.",
            action="Send {flows: [...], activeId?: '...'}",
        )
    flows = body.get("flows")
    if not isinstance(flows, list):
        return error_response(
            "VALIDATION",
            message="'flows' field must be an array.",
            action="Send flows as a JSON array of flow objects.",
        )
    try:
        _validate_size(body)
    except ValidationError as exc:
        return error_response("PAYLOAD_TOO_LARGE", message=str(exc))
    with _LOCK:
        _write_library({"flows": flows, "activeId": body.get("activeId")})
    return jsonify({"ok": True, "count": min(len(flows), _CAP)})


@flow_library_bp.route("/api/flows", methods=["DELETE"])
def clear_flows():
    with _LOCK:
        _write_library({"flows": [], "activeId": None})
    return jsonify({"ok": True})
