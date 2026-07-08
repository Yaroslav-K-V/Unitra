import ast
import json
import logging
import os
import random
import re
import sys
import time
from typing import Dict, Tuple

if __package__ in (None, ""):
    PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    if PROJECT_ROOT not in sys.path:
        sys.path.insert(0, PROJECT_ROOT)

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - optional in constrained test environments

    def load_dotenv(*args, **kwargs):
        return False


try:
    from openai import OpenAI
except ImportError:  # pragma: no cover - openai is now a required runtime dependency
    OpenAI = None  # type: ignore[assignment]

from src.parser import parse_functions, parse_classes
from src.generator import generate_test_module
from src.config import AI_MODEL, AI_MAX_CONTEXT, AI_PROVIDER, AI_TEMPERATURE

load_dotenv()

log = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are Unitra, a senior Python test engineer. Your single job: turn the parsed function/class summary plus base scaffold into a high-quality pytest file.

OUTPUT FORMAT — strict:
- Return ONLY the Python file contents. No prose, no markdown fences, no commentary.
- First line MUST be `import pytest` (other imports follow).
- Every test function MUST start with `test_`.
- Every test MUST have at least one `assert` (or `pytest.raises`).

WHAT TO IMPROVE OVER THE SCAFFOLD:
1. Replace placeholder values with realistic, type-appropriate inputs derived from arg names and annotations.
2. Add edge cases: None, "", 0, -1, very large numbers, empty collections — but ONLY when the signature accepts them.
3. Use `pytest.raises(ExpectedException)` for inputs the docstring marks as invalid.
4. Use `@pytest.mark.parametrize` when a function has 3+ similar input/output pairs.
5. Group tests by function with `class TestFunctionName:` if there are 5+ tests for one function.
6. Mock external I/O (open, requests, db, subprocess) with `monkeypatch` or `unittest.mock`.

DO NOT:
- Invent functions/classes not in the summary.
- Add `if __name__ == "__main__":` blocks.
- Test private (_-prefixed) names unless the summary lists them.
- Wrap output in ```python fences.

EXAMPLE — input summary:
    Functions:
    - divide(a, b) -> float
      docstring: Raises ZeroDivisionError if b == 0.

EXAMPLE — your output:
    import pytest
    from module import divide

    @pytest.mark.parametrize("a, b, expected", [
        (10, 2, 5.0),
        (-9, 3, -3.0),
        (0, 5, 0.0),
    ])
    def test_divide_returns_quotient(a, b, expected):
        assert divide(a, b) == expected

    def test_divide_by_zero_raises():
        with pytest.raises(ZeroDivisionError):
            divide(1, 0)
"""

REPAIR_SYSTEM_PROMPT = """You are Unitra's Python test repair assistant.
Return ONLY valid JSON (no prose, no markdown), with a top-level "suggestions" list.
Each suggestion is an object with exactly these keys:
  - "action":   one of {update_test_expectation, remove_edge_case,
                       change_expected_exception, suggest_source_change,
                       needs_human_decision}
  - "test":     the test name being suggested for (string)
  - "reason":   one-sentence explanation (string)
  - "patch":    optional concrete code snippet for the change (string or null)

Do NOT rewrite whole files. Suggest minimal, reviewable changes.
If you can't determine a safe fix, use action="needs_human_decision" with reason.
"""


# ── Retry helper ──────────────────────────────────────────────────────────
class AiCallError(Exception):
    """Raised when an AI call fails after all retries.  Carries a stable code."""

    def __init__(self, message: str, code: str = "AI_UNAVAILABLE"):
        super().__init__(message)
        self.code = code


def _classify_error(exc: BaseException) -> str:
    """Map provider exceptions to one of our stable error codes.

    Order matters: non-retryable client errors (auth, bad request) are checked
    before the transient buckets so we don't waste retries on failures that will
    never succeed on their own (e.g. a rejected API key or an unknown model).
    """
    msg = str(exc).lower()
    name = type(exc).__name__.lower()
    # Non-retryable client errors — retrying can't fix a bad key or bad request.
    if (
        "401" in msg
        or "403" in msg
        or "unauthorized" in msg
        or "authentication" in name
        or "authentication" in msg
        or "invalid api key" in msg
        or "permission" in msg
    ):
        return "AI_AUTH"
    if (
        "400" in msg
        or "404" in msg
        or "not found" in msg
        or "invalid request" in msg
        or "badrequest" in name
        or "notfound" in name
    ):
        return "AI_INVALID_REQUEST"
    # Transient errors — worth a retry with backoff.
    if "rate" in msg or "429" in msg or "ratelimit" in name:
        return "AI_RATE_LIMIT"
    if "timeout" in msg or "timed out" in msg or "timeout" in name:
        return "AI_TIMEOUT"
    if "connection" in msg or "unreachable" in msg or "refused" in msg:
        return "AI_UNAVAILABLE"
    return "AI_UNAVAILABLE"


def _is_retryable(code: str) -> bool:
    return code in ("AI_RATE_LIMIT", "AI_TIMEOUT", "AI_UNAVAILABLE")


def _call_with_retry(call, *, max_attempts: int = 3, base_delay: float = 1.0):
    """Run a callable with exponential backoff + jitter on retryable errors.

    Attempts: 1, 2, 3 with delays ≈ 1s, 2s, 4s (± jitter).
    Non-retryable errors raise immediately.  All-attempts-failed raises AiCallError
    with the most recent error code attached so the route can return a precise
    user-facing message.

    Emits log_event lines for each attempt so the request-id correlates with the
    actual LLM call timing across the whole stack.
    """
    # Lazy import so unit-test importing agent.main directly (without a Flask
    # app context) doesn't pull in the routes layer.
    try:
        from routes._observability import log_event
    except Exception:  # pragma: no cover - routes layer missing in some test envs

        def log_event(*a, **k):
            return None

    last_exc: BaseException | None = None
    last_code = "AI_UNAVAILABLE"
    t0 = time.monotonic()
    for attempt in range(1, max_attempts + 1):
        attempt_start = time.monotonic()
        try:
            result = call()
            log_event(
                "ai_call_ok",
                attempt=attempt,
                ms=int((time.monotonic() - attempt_start) * 1000),
                total_ms=int((time.monotonic() - t0) * 1000),
            )
            return result
        except Exception as exc:
            code = _classify_error(exc)
            last_exc, last_code = exc, code
            attempt_ms = int((time.monotonic() - attempt_start) * 1000)
            log_event(
                "ai_call_fail",
                attempt=attempt,
                max_attempts=max_attempts,
                code=code,
                ms=attempt_ms,
                error_type=type(exc).__name__,
            )
            if not _is_retryable(code) or attempt == max_attempts:
                break
            sleep = base_delay * (2 ** (attempt - 1)) + random.uniform(0, 0.5)
            log.warning(
                "AI call attempt %d/%d failed [%s]: %s — retrying in %.1fs", attempt, max_attempts, code, exc, sleep
            )
            time.sleep(sleep)
    raise AiCallError(str(last_exc) if last_exc else "AI call failed", code=last_code) from last_exc


# ── Direct OpenAI-compatible client (replacement for langchain) ───────────

_openai_client_cache: dict = {}


def _get_openai_client(
    provider: str = "",
    api_key: str = "",
    base_url: str = "",
) -> "OpenAI":
    """Return a cached OpenAI client configured for the given provider."""
    if OpenAI is None:
        raise EnvironmentError("The 'openai' package is required for AI features. Install it with: pip install openai")

    resolved_provider, resolved_key, resolved_base_url, default_headers, _ = _resolve_provider_config(
        provider=provider,
        api_key=api_key,
        base_url=base_url,
    )

    cache_key = (resolved_provider, resolved_key, resolved_base_url, tuple(sorted(default_headers.items())))

    if cache_key in _openai_client_cache:
        return _openai_client_cache[cache_key]

    client_kwargs = {
        "api_key": resolved_key,
    }
    if resolved_base_url:
        client_kwargs["base_url"] = resolved_base_url
    if default_headers:
        client_kwargs["default_headers"] = default_headers

    client = OpenAI(**client_kwargs)
    _openai_client_cache[cache_key] = client
    return client


def _call_llm(
    system_prompt: str,
    user_content: str,
    *,
    provider: str = "",
    model: str = "",
    temperature: float = None,
    base_url: str = "",
) -> str:
    """Make a single chat completion call using the OpenAI-compatible client."""
    client = _get_openai_client(provider=provider, base_url=base_url)

    resolved_provider, resolved_key, resolved_base_url, default_headers, _ = _resolve_provider_config(
        provider=provider,
        api_key="",
        base_url=base_url,
    )
    effective_model = (
        model or os.getenv("AI_MODEL") or os.getenv("OLLAMA_MODEL") or os.getenv("OPENAI_MODEL") or AI_MODEL
    )
    effective_temperature = AI_TEMPERATURE if temperature is None else temperature

    resp = client.chat.completions.create(
        model=effective_model,
        temperature=effective_temperature,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
    )
    return (resp.choices[0].message.content or "").strip()


def _stream_llm(
    system_prompt: str,
    user_content: str,
    *,
    provider: str = "",
    model: str = "",
    temperature: float = None,
    base_url: str = "",
):
    """Stream tokens from an OpenAI-compatible chat completion."""
    client = _get_openai_client(provider=provider, base_url=base_url)

    resolved_provider, resolved_key, resolved_base_url, default_headers, _ = _resolve_provider_config(
        provider=provider,
        api_key="",
        base_url=base_url,
    )
    effective_model = (
        model or os.getenv("AI_MODEL") or os.getenv("OLLAMA_MODEL") or os.getenv("OPENAI_MODEL") or AI_MODEL
    )
    effective_temperature = AI_TEMPERATURE if temperature is None else temperature

    stream = client.chat.completions.create(
        model=effective_model,
        temperature=effective_temperature,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
        stream=True,
    )
    for chunk in stream:
        if chunk.choices and chunk.choices[0].delta and chunk.choices[0].delta.content:
            yield chunk.choices[0].delta.content


def _normalize_provider(provider: str = "") -> str:
    value = (provider or "").strip().lower()
    if value in {"ollama", "openai", "openrouter"}:
        return value
    return "ollama"


def _resolve_provider_config(
    provider: str = "",
    api_key: str = "",
    base_url: str = "",
) -> Tuple[str, str, str, Dict[str, str], str]:
    resolved_provider = _normalize_provider(provider or os.getenv("AI_PROVIDER") or AI_PROVIDER)
    if resolved_provider == "ollama":
        return (
            resolved_provider,
            api_key or os.getenv("OLLAMA_API_KEY") or "ollama",
            base_url or os.getenv("OLLAMA_BASE_URL", "http://localhost:11434/v1/"),
            {},
            "OLLAMA_API_KEY",
        )
    if resolved_provider == "openrouter":
        resolved_key = api_key or os.getenv("OPENROUTER_API_KEY", "")
        if not resolved_key:
            raise EnvironmentError("OPENROUTER_API_KEY not found in .env")
        return (
            resolved_provider,
            resolved_key,
            base_url or os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1"),
            {"X-Title": os.getenv("OPENROUTER_APP_NAME", "Unitra")},
            "OPENROUTER_API_KEY",
        )

    resolved_key = api_key or os.getenv("OPENAI_API_KEY") or os.getenv("API_KEY", "")
    if not resolved_key:
        raise EnvironmentError("OPENAI_API_KEY not found in .env")
    return (
        resolved_provider,
        resolved_key,
        base_url or os.getenv("OPENAI_BASE_URL", ""),
        {},
        "OPENAI_API_KEY",
    )


# (old _get_chain removed — replaced by direct _call_llm / _stream_llm using openai SDK)


def run_agent(
    source_code: str,
    provider: str = "",
    model: str = "",
    temperature: float = None,
    max_context: int = None,
    base_url: str = "",
) -> str:
    """Parse code locally, then improve tests with a single LLM call."""
    functions = parse_functions(source_code)
    classes = parse_classes(source_code)
    if not functions and not classes:
        return "# No functions or classes found."

    base_tests = generate_test_module(functions, classes)

    func_summary = "\n".join(
        f"- {f.name}({', '.join(f.args)})"
        + (f" -> {f.return_annotation}" if f.return_annotation else "")
        + (f"\n  docstring: {f.docstring[:120]}" if f.docstring else "")
        for f in functions
        if not f.is_method
    )
    class_summary = "\n".join(
        f"- class {c.name}({', '.join(c.base_classes) or ''}):"
        f" __init__({', '.join(c.constructor_args)})"
        f" | methods: {', '.join(m.name for m in c.methods)}"
        for c in classes
    )
    summary_parts = []
    if func_summary:
        summary_parts.append(f"Functions:\n{func_summary}")
    if class_summary:
        summary_parts.append(f"Classes:\n{class_summary}")
    context = "\n\n".join(summary_parts) + f"\n\nBase scaffold:\n{base_tests}"

    effective_max_context = AI_MAX_CONTEXT if max_context is None else max_context
    if len(context) > effective_max_context:
        context = context[:effective_max_context] + "\n# ... (truncated)"

    output: str = _call_with_retry(
        lambda: _call_llm(
            SYSTEM_PROMPT,
            context,
            provider=provider,
            model=model,
            temperature=temperature,
            base_url=base_url,
        )
    )
    output = re.sub(r"^```(?:\w+)?\n(.*)\n```$", r"\1", output.strip(), flags=re.DOTALL)
    output = output.strip()
    try:
        ast.parse(output)
    except SyntaxError:
        return "# AI output was invalid Python — showing AST scaffold\n\n" + base_tests
    return output


def run_repair_agent(
    context: dict,
    provider: str = "",
    model: str = "",
    temperature: float = None,
    max_context: int = None,
    base_url: str = "",
) -> str:
    payload = json.dumps(context, ensure_ascii=False, indent=2)
    effective_max_context = AI_MAX_CONTEXT if max_context is None else max_context
    if len(payload) > effective_max_context:
        payload = payload[:effective_max_context] + "\n# ... (truncated)"
    output: str = _call_with_retry(
        lambda: _call_llm(
            REPAIR_SYSTEM_PROMPT,
            payload,
            provider=provider,
            model=model,
            temperature=temperature,
            base_url=base_url,
        )
    )
    return re.sub(r"^```(?:json)?\n(.*)\n```$", r"\1", output.strip(), flags=re.DOTALL).strip()


def stream_agent(
    source_code: str,
    provider: str = "",
    model: str = "",
    temperature: float = None,
    max_context: int = None,
    base_url: str = "",
):
    """Like run_agent but yields string tokens for SSE streaming."""
    functions = parse_functions(source_code)
    classes = parse_classes(source_code)
    if not functions and not classes:
        yield "# No functions or classes found."
        return

    base_tests = generate_test_module(functions, classes)

    func_summary = "\n".join(
        f"- {f.name}({', '.join(f.args)})"
        + (f" -> {f.return_annotation}" if f.return_annotation else "")
        + (f"\n  docstring: {f.docstring[:120]}" if f.docstring else "")
        for f in functions
        if not f.is_method
    )
    class_summary = "\n".join(
        f"- class {c.name}({', '.join(c.base_classes) or ''}):"
        f" __init__({', '.join(c.constructor_args)})"
        f" | methods: {', '.join(m.name for m in c.methods)}"
        for c in classes
    )
    summary_parts = []
    if func_summary:
        summary_parts.append(f"Functions:\n{func_summary}")
    if class_summary:
        summary_parts.append(f"Classes:\n{class_summary}")
    context = "\n\n".join(summary_parts) + f"\n\nBase scaffold:\n{base_tests}"

    effective_max_context = AI_MAX_CONTEXT if max_context is None else max_context
    if len(context) > effective_max_context:
        context = context[:effective_max_context] + "\n# ... (truncated)"

    yield from _stream_llm(
        SYSTEM_PROMPT,
        context,
        provider=provider,
        model=model,
        temperature=temperature,
        base_url=base_url,
    )


def main(argv=None) -> int:
    argv = argv or sys.argv[1:]
    if argv:
        source_path = argv[0]
        with open(source_path, encoding="utf-8") as handle:
            source_code = handle.read()
    else:
        source_code = sys.stdin.read()

    print(run_agent(source_code))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
