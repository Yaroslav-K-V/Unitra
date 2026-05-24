import ast
import json
import logging
from flask import Blueprint, Response, jsonify, request, stream_with_context

from routes._limiter import limiter

log = logging.getLogger(__name__)

from src.application.ai_policy import AiPolicy
from src.application.exceptions import ValidationError
from src.application.models import SaveSettingsRequest
from src.container import get_container, reset_container

generate_bp = Blueprint("generate", __name__)

_DEF_TYPES = (
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.ClassDef,
    ast.Import,
    ast.ImportFrom,
)


def _definitions_only(source: str) -> str:
    """Return only class/function defs and imports — skips module-level statements."""
    try:
        tree = ast.parse(source)
    except SyntaxError as e:
        log.debug("Syntax error stripping module code: %s", e)
        return source
    lines = source.splitlines()
    parts = []
    for node in tree.body:
        if isinstance(node, _DEF_TYPES):
            parts.append("\n".join(lines[node.lineno - 1 : node.end_lineno]))
    return "\n\n".join(parts)


def _count_tests(test_code: str) -> int:
    """Count how many test functions are in the generated test code."""
    return test_code.count("\ndef test_")


@generate_bp.route("/scan-count", methods=["GET"])
def scan_count():
    folder = request.args.get("folder", "")
    try:
        result = get_container().generation.scan_count(folder)
    except ValidationError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"count": result.count})


@generate_bp.route("/generate", methods=["POST"])
@limiter.limit("10 per minute")
def generate():
    data = request.get_json()
    code = data.get("code", "")
    log.info("generate: %d chars of source code", len(code))
    try:
        result = get_container().generation.generate_from_code(code)
    except ValidationError as exc:
        log.warning("generate: validation error — %s", exc)
        return jsonify({"error": str(exc)}), 400
    log.info(
        "generate: OK — %d function(s), %d class(es), %d test(s)",
        getattr(result, "functions_found", 0),
        getattr(result, "classes_found", 0),
        getattr(result, "tests_generated", 0),
    )
    return jsonify(result.__dict__)


@generate_bp.route("/generate-files", methods=["POST"])
def generate_files():
    try:
        result = get_container().generation.generate_from_paths(request.get_json().get("paths", []))
    except ValidationError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(result.__dict__)


@generate_bp.route("/generate-project", methods=["POST"])
def generate_project():
    try:
        result = get_container().generation.generate_from_folder(request.get_json().get("folder", ""))
    except ValidationError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(result.__dict__)


@generate_bp.route("/settings/save", methods=["POST"])
def settings_save():
    from routes._errors import set_debug_mode  # local import to avoid cycle
    from routes._observability import log_event

    body = request.get_json() or {}
    log_event(
        "settings_save_request",
        provider=body.get("provider", ""),
        model=body.get("model", ""),
        has_api_key=bool(body.get("api_key")),
        base_url=body.get("base_url", ""),
        debug=body.get("debug"),
    )
    # ValidationError (missing credentials, bad base_url) → structured 400 via
    # app-level handler.  No more try/except wallpaper.
    result = get_container().settings.save_settings(
        SaveSettingsRequest(
            provider=body.get("provider", ""),
            api_key=body.get("api_key", ""),
            model=body.get("model", ""),
            # Sentinels: missing → leave alone, "" → clear, "http…" → save
            base_url=body.get("base_url") if "base_url" in body else None,
            show_hints=body.get("show_hints"),
            debug=body.get("debug"),
            ai_policy=AiPolicy.from_dict(body.get("ai_policy", {})) if "ai_policy" in body else None,
        )
    )
    reset_container()
    # Apply the debug toggle immediately so subsequent error responses
    # include tracebacks without an app restart.
    if body.get("debug") is not None:
        set_debug_mode(bool(body.get("debug")))
    log_event(
        "settings_save_ok",
        provider=result.provider,
        model=result.model,
        base_url=result.base_url,
        debug=result.debug,
    )
    return jsonify(
        {
            "ok": result.saved,
            "provider": result.provider,
            "model": result.model,
            "api_key_set": result.api_key_set,
            "openai_api_key_set": result.openai_api_key_set,
            "openrouter_api_key_set": result.openrouter_api_key_set,
            "ollama_api_key_set": result.ollama_api_key_set,
            "base_url": result.base_url,
            "show_hints": result.show_hints,
            "debug": result.debug,
            "ai_policy": getattr(result, "ai_policy", AiPolicy()).to_dict(),
        }
    )


@generate_bp.route("/generate-ai", methods=["POST"])
@limiter.limit("10 per minute")
def generate_ai():
    from routes._errors import error_response

    data = request.get_json() or {}
    try:
        if "code" in data:
            result = get_container().ai_generation.generate_from_code(data["code"])
        elif "paths" in data:
            result = get_container().ai_generation.generate_from_paths(data["paths"])
        elif "file" in data:
            result = get_container().ai_generation.generate_from_file(data["file"])
        elif "folder" in data:
            result = get_container().ai_generation.generate_from_folder(data["folder"])
        else:
            return error_response(
                "VALIDATION",
                message="No input provided.",
                action="Send one of: code, paths, file, folder.",
            )
    # ValidationError + AiCallError are caught by app-level handlers;
    # EnvironmentError covers missing API keys for OpenAI/OpenRouter.
    except EnvironmentError as exc:
        return error_response(
            "AI_UNAVAILABLE",
            message=str(exc),
            action="Configure the AI provider in Settings or set the API key in .env.",
            status=503,
            exc=exc,
        )
    return jsonify(result.__dict__)


@generate_bp.route("/generate-ai-stream", methods=["GET"])
@limiter.limit("10 per minute")
def generate_ai_stream():
    source_code = request.args.get("code", "")

    def generate():
        try:
            for token in get_container().ai_generation.stream_from_code(source_code):
                yield f"data: {json.dumps({'token': token})}\n\n"
        except EnvironmentError as exc:
            yield f"data: {json.dumps({'error': str(exc)})}\n\n"
        except Exception as exc:
            yield f"data: {json.dumps({'error': f'Agent error: {exc}'})}\n\n"
        yield "event: done\ndata: {}\n\n"

    return Response(stream_with_context(generate()), mimetype="text/event-stream")
