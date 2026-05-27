"""Tests for src/infrastructure/ai_runner.py.

ai_runner is the thin wrapper that the AiGenerationService talks to.  It
loads the .env, hands work off to agent.main (run_agent / stream_agent /
run_repair_agent), and parses repair output into structured suggestions.

These tests mock at the agent layer (run_agent / stream_agent /
run_repair_agent) so no real LangChain calls are made.  They verify:
  - per-instance defaults and per-call overrides interact correctly
  - .env is loaded before each invocation
  - base_url is forwarded through to the agent
  - repair output is parsed correctly in success/failure cases
"""

from __future__ import annotations

import json
import unittest.mock as mock

import pytest

from src.infrastructure.ai_runner import AgentAiRunner


# ── run / run_with_overrides ────────────────────────────────────────────────


class TestRun:
    def test_uses_instance_defaults(self):
        runner = AgentAiRunner(
            env_path="",
            provider="openai",
            model="gpt-5.4-mini",
            temperature=0.4,
            max_context=4000,
        )
        with mock.patch("src.infrastructure.ai_runner.run_agent", return_value="OK") as ra:
            out = runner.run("def f(): return 1")
        assert out == "OK"
        kwargs = ra.call_args.kwargs
        assert kwargs["provider"] == "openai"
        assert kwargs["model"] == "gpt-5.4-mini"
        assert kwargs["temperature"] == 0.4
        assert kwargs["max_context"] == 4000

    def test_per_call_override_wins_over_instance_defaults(self):
        runner = AgentAiRunner(provider="openai", model="gpt-5.4")
        with mock.patch("src.infrastructure.ai_runner.run_agent", return_value="OK") as ra:
            runner.run_with_overrides(
                "def f(): return 1",
                provider="ollama",
                model="llama3.3",
                temperature=0.1,
                max_context=2000,
                base_url="http://localhost:11434/v1/",
            )
        kwargs = ra.call_args.kwargs
        assert kwargs["provider"] == "ollama"
        assert kwargs["model"] == "llama3.3"
        assert kwargs["temperature"] == 0.1
        assert kwargs["max_context"] == 2000
        assert kwargs["base_url"] == "http://localhost:11434/v1/"

    def test_zero_temperature_is_respected_not_treated_as_falsy(self):
        """Bug guard: `temperature or default` would clobber an explicit 0."""
        runner = AgentAiRunner(temperature=0.7)
        with mock.patch("src.infrastructure.ai_runner.run_agent", return_value="OK") as ra:
            runner.run_with_overrides("x", temperature=0.0)
        assert ra.call_args.kwargs["temperature"] == 0.0

    def test_empty_overrides_fall_back_to_instance_defaults(self):
        runner = AgentAiRunner(provider="openai", model="gpt-5.4")
        with mock.patch("src.infrastructure.ai_runner.run_agent", return_value="OK") as ra:
            runner.run_with_overrides("x", provider="", model="")
        kwargs = ra.call_args.kwargs
        assert kwargs["provider"] == "openai"
        assert kwargs["model"] == "gpt-5.4"

    def test_load_env_called_before_invocation(self, tmp_path):
        env = tmp_path / ".env"
        env.write_text("OPENAI_API_KEY=sk-test\n")
        runner = AgentAiRunner(env_path=str(env))
        with (
            mock.patch("src.infrastructure.ai_runner.load_dotenv") as ld,
            mock.patch("src.infrastructure.ai_runner.run_agent", return_value="OK"),
        ):
            runner.run("x")
        ld.assert_called_once_with(str(env), override=True)

    def test_load_env_skipped_when_no_path(self):
        runner = AgentAiRunner(env_path="")
        with (
            mock.patch("src.infrastructure.ai_runner.load_dotenv") as ld,
            mock.patch("src.infrastructure.ai_runner.run_agent", return_value="OK"),
        ):
            runner.run("x")
        ld.assert_not_called()


# ── stream / stream_with_overrides ──────────────────────────────────────────


class TestStream:
    def test_stream_yields_through(self):
        runner = AgentAiRunner(provider="ollama", model="llama3.3")

        def fake_stream(source_code, **kwargs):
            assert kwargs["provider"] == "ollama"
            assert kwargs["model"] == "llama3.3"
            yield "import "
            yield "pytest\n"

        with mock.patch("src.infrastructure.ai_runner.stream_agent", side_effect=fake_stream):
            chunks = list(runner.stream("def f(): return 1"))
        assert chunks == ["import ", "pytest\n"]

    def test_stream_overrides_forwarded(self):
        runner = AgentAiRunner(provider="ollama")
        captured = {}

        def fake_stream(source_code, **kwargs):
            captured.update(kwargs)
            yield "x"

        with mock.patch("src.infrastructure.ai_runner.stream_agent", side_effect=fake_stream):
            list(
                runner.stream_with_overrides(
                    "src",
                    provider="openai",
                    model="gpt-5.4",
                    base_url="https://api.openai.com/v1",
                )
            )
        assert captured["provider"] == "openai"
        assert captured["model"] == "gpt-5.4"
        assert captured["base_url"] == "https://api.openai.com/v1"


# ── repair / _parse_repair_output ───────────────────────────────────────────


class TestRepair:
    def test_parses_valid_json_list(self):
        runner = AgentAiRunner()
        suggestions = [{"action": "update_test_expectation", "test": "test_x", "reason": "off-by-one"}]
        raw = json.dumps({"suggestions": suggestions})
        with mock.patch("src.infrastructure.ai_runner.run_repair_agent", return_value=raw):
            out = runner.repair({"failure": "..."})
        assert out == suggestions

    def test_strips_markdown_fences(self):
        runner = AgentAiRunner()
        wrapped = "```json\n" + json.dumps({"suggestions": [{"action": "remove_edge_case"}]}) + "\n```"
        with mock.patch("src.infrastructure.ai_runner.run_repair_agent", return_value=wrapped):
            out = runner.repair({})
        assert out == [{"action": "remove_edge_case"}]

    def test_falls_back_to_needs_human_decision_on_invalid_json(self):
        runner = AgentAiRunner()
        with mock.patch("src.infrastructure.ai_runner.run_repair_agent", return_value="not json at all"):
            out = runner.repair({})
        assert len(out) == 1
        assert out[0]["action"] == "needs_human_decision"
        assert "not valid JSON" in out[0]["reason"]
        assert "not json at all" in out[0]["details"]

    def test_truncates_huge_invalid_output(self):
        runner = AgentAiRunner()
        huge = "x" * 5000
        with mock.patch("src.infrastructure.ai_runner.run_repair_agent", return_value=huge):
            out = runner.repair({})
        # Details capped at 1000 chars (per AgentAiRunner._parse_repair_output)
        assert len(out[0]["details"]) <= 1000

    def test_bare_list_response_passes_through(self):
        runner = AgentAiRunner()
        with mock.patch(
            "src.infrastructure.ai_runner.run_repair_agent", return_value='[{"action":"remove_edge_case"}]'
        ):
            out = runner.repair({})
        assert out == [{"action": "remove_edge_case"}]

    def test_overrides_forwarded_to_repair_agent(self):
        runner = AgentAiRunner(provider="ollama")
        captured = {}

        def fake_repair(context, **kwargs):
            captured.update(kwargs)
            return '{"suggestions": []}'

        with mock.patch("src.infrastructure.ai_runner.run_repair_agent", side_effect=fake_repair):
            runner.repair_with_overrides(
                {"any": "context"},
                provider="openai",
                model="gpt-5.4",
                base_url="https://api.openai.com/v1",
            )
        assert captured["provider"] == "openai"
        assert captured["model"] == "gpt-5.4"
        assert captured["base_url"] == "https://api.openai.com/v1"


# ── End-to-end: AiCallError from agent layer propagates ─────────────────────


def test_aicallerror_from_agent_bubbles_up():
    """If the underlying agent.run_agent raises AiCallError after retries,
    the runner doesn't swallow it — the route layer needs the code."""
    pytest.importorskip("agent.main")
    from agent.main import AiCallError

    runner = AgentAiRunner()
    with mock.patch(
        "src.infrastructure.ai_runner.run_agent",
        side_effect=AiCallError("rate limited", code="AI_RATE_LIMIT"),
    ):
        with pytest.raises(AiCallError) as ei:
            runner.run("x")
    assert ei.value.code == "AI_RATE_LIMIT"
