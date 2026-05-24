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
    from langchain_core.prompts import ChatPromptTemplate
    from langchain_core.output_parsers import StrOutputParser
    from langchain_openai import ChatOpenAI
except ImportError:  # pragma: no cover - optional in constrained test environments
    ChatPromptTemplate = None
    StrOutputParser = None
    ChatOpenAI = None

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
    """Map provider exceptions to one of our stable error codes."""
    msg = str(exc).lower()
    name = type(exc).__name__.lower()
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
    """
    last_exc: BaseException | None = None
    last_code = "AI_UNAVAILABLE"
    for attempt in range(1, max_attempts + 1):
        try:
            return call()
        except Exception as exc:
            code = _classify_error(exc)
            last_exc, last_code = exc, code
            if not _is_retryable(code) or attempt == max_attempts:
                break
            sleep = base_delay * (2 ** (attempt - 1)) + random.uniform(0, 0.5)
            log.warning(
                "AI call attempt %d/%d failed [%s]: %s — retrying in %.1fs", attempt, max_attempts, code, exc, sleep
            )
            time.sleep(sleep)
    raise AiCallError(str(last_exc) if last_exc else "AI call failed", code=last_code) from last_exc


_chain_cache = {}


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


def _get_chain(
    provider: str = "",
    model: str = "",
    temperature: float = None,
    api_key: str = "",
    base_url: str = "",
    system_prompt: str = SYSTEM_PROMPT,
):
    if ChatOpenAI is None or ChatPromptTemplate is None or StrOutputParser is None:
        raise EnvironmentError("langchain_openai is not installed")
    resolved_provider, resolved_key, resolved_base_url, default_headers, _ = _resolve_provider_config(
        provider=provider,
        api_key=api_key,
        base_url=base_url,
    )
    effective_model = (
        model or os.getenv("AI_MODEL") or os.getenv("OLLAMA_MODEL") or os.getenv("OPENAI_MODEL") or AI_MODEL
    )
    effective_temperature = AI_TEMPERATURE if temperature is None else temperature
    cache_key = (
        resolved_provider,
        resolved_key,
        effective_model,
        effective_temperature,
        resolved_base_url,
        tuple(sorted(default_headers.items())),
        system_prompt,
    )
    if cache_key in _chain_cache:
        return _chain_cache[cache_key]
    llm_kwargs = {
        "model": effective_model,
        "temperature": effective_temperature,
        "api_key": resolved_key,
    }
    if resolved_base_url:
        llm_kwargs["base_url"] = resolved_base_url
    if default_headers:
        llm_kwargs["default_headers"] = default_headers
    llm = ChatOpenAI(**llm_kwargs)
    prompt = ChatPromptTemplate.from_messages(
        [
            ("system", system_prompt),
            ("human", "{context}"),
        ]
    )
    chain = prompt | llm | StrOutputParser()
    _chain_cache[cache_key] = chain
    return chain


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

    chain = _get_chain(
        provider=provider,
        model=model,
        temperature=temperature,
        base_url=base_url,
    )
    output: str = _call_with_retry(lambda: chain.invoke({"context": context}))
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
    chain = _get_chain(
        provider=provider,
        model=model,
        temperature=temperature,
        base_url=base_url,
        system_prompt=REPAIR_SYSTEM_PROMPT,
    )
    output: str = _call_with_retry(lambda: chain.invoke({"context": payload}))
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

    for chunk in _get_chain(
        provider=provider,
        model=model,
        temperature=temperature,
        base_url=base_url,
    ).stream({"context": context}):
        if isinstance(chunk, str):
            yield chunk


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
