"""Golden tests for AI prompt quality.

These tests don't make real LLM calls.  Instead they:
  1. Verify the SYSTEM_PROMPT contains the discipline we expect (output
     format rules, few-shot example, banned patterns) — so a careless edit
     can't silently regress prompt quality.
  2. Drive run_agent() with a fake chain that records what it received, so
     we can assert the context we send has the right shape (function
     summary + scaffold) and the right size guardrails.
  3. Drive run_agent() with a fake chain that returns crafted output to
     verify the post-processing (fence stripping, syntax check, fallback)
     behaves the way we documented.

If we ever regress prompt quality or context shape, these break loudly.
"""

from __future__ import annotations

import unittest.mock as mock

import pytest

# Some imports require langchain to be installed; the module degrades to None
# stubs when it isn't.  We need real langchain for these tests since we
# replace the chain inside _get_chain by patching the cache.
agent_main = pytest.importorskip("agent.main")


# ── 1. SYSTEM_PROMPT discipline ────────────────────────────────────────────


class TestSystemPromptDiscipline:
    """The prompt is our product contract with the LLM.  Lock it down."""

    def test_prompt_forbids_markdown_fences(self):
        assert (
            "no markdown" in agent_main.SYSTEM_PROMPT.lower()
            or "no fences" in agent_main.SYSTEM_PROMPT.lower()
            or "do not" in agent_main.SYSTEM_PROMPT.lower()
            and "fence" in agent_main.SYSTEM_PROMPT.lower()
        )

    def test_prompt_requires_import_pytest_first_line(self):
        prompt = agent_main.SYSTEM_PROMPT
        # Either "first line" + "import pytest" appears, or the few-shot example shows it.
        assert "import pytest" in prompt
        assert "first line" in prompt.lower() or "must" in prompt.lower()

    def test_prompt_mentions_pytest_raises_for_exceptions(self):
        assert "pytest.raises" in agent_main.SYSTEM_PROMPT

    def test_prompt_mentions_parametrize(self):
        assert "parametrize" in agent_main.SYSTEM_PROMPT.lower()

    def test_prompt_contains_few_shot_example(self):
        # The example should show both parametrize and pytest.raises.
        prompt = agent_main.SYSTEM_PROMPT
        assert "EXAMPLE" in prompt or "example" in prompt.lower()
        assert "@pytest.mark.parametrize" in prompt
        # The example output must itself follow the rules — first line is import pytest.
        assert prompt.count("import pytest") >= 2  # one in rules, one in example

    def test_prompt_forbids_inventing_functions(self):
        prompt = agent_main.SYSTEM_PROMPT.lower()
        assert "do not" in prompt
        assert "invent" in prompt or "not in the summary" in prompt

    def test_prompt_forbids_main_block(self):
        # `if __name__ == "__main__"` doesn't belong in test files.
        assert "__main__" in agent_main.SYSTEM_PROMPT

    def test_repair_prompt_requires_json_only(self):
        rp = agent_main.REPAIR_SYSTEM_PROMPT
        assert "JSON" in rp
        assert "suggestions" in rp
        # Each suggestion has the documented action set
        for action in [
            "update_test_expectation",
            "remove_edge_case",
            "change_expected_exception",
            "suggest_source_change",
            "needs_human_decision",
        ]:
            assert action in rp


# ── 2. Context shape — what we send to the LLM ─────────────────────────────


def _stub_chain(captured: dict, output: str = "import pytest\n\ndef test_x():\n    assert True\n"):
    """Build a fake chain that records the input and returns canned output."""
    chain = mock.MagicMock()

    def _invoke(payload):
        captured["context"] = payload["context"]
        captured["calls"] = captured.get("calls", 0) + 1
        return output

    chain.invoke.side_effect = _invoke
    return chain


class TestContextShape:
    """Verify run_agent builds the context the prompt expects."""

    def setup_method(self):
        # Clear the chain cache so our patched _get_chain is hit fresh.
        agent_main._chain_cache.clear()

    def test_context_includes_function_signature_and_docstring(self):
        captured = {}
        with mock.patch.object(agent_main, "_get_chain", return_value=_stub_chain(captured)):
            agent_main.run_agent(
                'def divide(a, b):\n    """Raises ZeroDivisionError when b is 0."""\n    return a / b\n'
            )
        ctx = captured["context"]
        assert "divide" in ctx
        assert "a, b" in ctx
        # Docstring should make it into the summary so the model can use it.
        assert "ZeroDivisionError" in ctx
        # Base scaffold should also appear.
        assert "Base scaffold:" in ctx

    def test_context_includes_class_summary(self):
        captured = {}
        with mock.patch.object(agent_main, "_get_chain", return_value=_stub_chain(captured)):
            agent_main.run_agent(
                "class Calculator:\n"
                "    def __init__(self, base=0):\n"
                "        self.base = base\n"
                "    def add(self, n):\n"
                "        return self.base + n\n"
            )
        ctx = captured["context"]
        assert "Calculator" in ctx
        assert "__init__" in ctx
        assert "add" in ctx

    def test_context_truncates_when_too_large(self):
        captured = {}
        # Many functions → large context summary (each function makes it into the prompt).
        many_funcs = "\n\n".join(
            f"def func_{i}(arg_{i}_a, arg_{i}_b):\n    return arg_{i}_a + arg_{i}_b" for i in range(200)
        )
        with mock.patch.object(agent_main, "_get_chain", return_value=_stub_chain(captured)):
            agent_main.run_agent(many_funcs, max_context=500)
        ctx = captured["context"]
        assert len(ctx) <= 600  # 500 + truncation marker length
        assert "truncated" in ctx

    def test_empty_source_short_circuits_without_calling_llm(self):
        captured = {}
        with mock.patch.object(agent_main, "_get_chain", return_value=_stub_chain(captured)):
            result = agent_main.run_agent("# just a comment\n")
        # No LLM call when there's nothing to summarise.
        assert captured.get("calls", 0) == 0
        assert "No functions or classes found" in result


# ── 3. Output post-processing ──────────────────────────────────────────────


class TestOutputProcessing:
    def setup_method(self):
        agent_main._chain_cache.clear()

    def test_strips_python_markdown_fences(self):
        captured = {}
        wrapped = "```python\nimport pytest\n\ndef test_x():\n    assert True\n```"
        with mock.patch.object(agent_main, "_get_chain", return_value=_stub_chain(captured, output=wrapped)):
            result = agent_main.run_agent("def f(): return 1")
        assert not result.startswith("```")
        assert "import pytest" in result

    def test_falls_back_to_scaffold_when_output_invalid_python(self):
        captured = {}
        garbage = "this is not [valid python @@@ at all"
        with mock.patch.object(agent_main, "_get_chain", return_value=_stub_chain(captured, output=garbage)):
            result = agent_main.run_agent("def f(): return 1")
        # When parsing fails, the comment + AST scaffold come back.
        assert "AI output was invalid Python" in result
        assert "def test_f" in result  # AST-generated scaffold

    def test_retry_kicks_in_on_transient_error(self):
        agent_main._chain_cache.clear()
        chain = mock.MagicMock()
        calls = {"n": 0}

        def flaky_invoke(payload):
            calls["n"] += 1
            if calls["n"] == 1:
                raise TimeoutError("provider timed out")
            return "import pytest\n\ndef test_ok():\n    assert True\n"

        chain.invoke.side_effect = flaky_invoke
        with (
            mock.patch.object(agent_main, "_get_chain", return_value=chain),
            mock.patch.object(agent_main, "time") as mock_time,
        ):
            mock_time.sleep = lambda s: None  # don't actually sleep
            result = agent_main.run_agent("def f(): return 1")
        assert calls["n"] == 2
        assert "test_ok" in result
