"""AgentOrchestrator — drives generation / repair / explain agent profiles."""

import ast
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import logging
import os
import re
import time
from typing import Any, Callable, List, Optional

from src.application.workspace_models import (
    AgentProfile,
    AnalysisArtifact,
    FailureAnalysisArtifact,
    GenerationArtifact,
    MANAGED_HEADER,
    TestPlanArtifact,
    USER_BLOCK_BEGIN,
    USER_BLOCK_END,
    WorkspaceConfig,
)
from src.generator_plugins import GeneratorRegistry
from src.generator import generate_conftest
from src.parser import parse_classes, parse_functions

log = logging.getLogger(__name__)


AI_REPAIR_ACTIONS = {
    "update_test_expectation",
    "remove_edge_case",
    "change_expected_exception",
    "suggest_source_change",
    "needs_human_decision",
}
AI_REPAIR_ELIGIBLE_CATEGORIES = {
    "assertion_mismatch",
    "wrong_exception_type",
    "runtime_error",
}
_EXCEPTION_NAME_PATTERN = re.compile(r"\b([A-Za-z_][\w.]*(?:Error|Exception)):")


# build_source_binding_preamble and its private helpers live in
# _workspace_common.py — single source of truth, used by both
# AgentOrchestrator and WorkspaceJobService.
from src.application._workspace_common import build_source_binding_preamble  # noqa: F401


class AgentOrchestrator:
    def __init__(
        self,
        source_loader,
        planner,
        ai_runner=None,
        generator_registry=None,
        generation_cache=None,
    ):
        self._source_loader = source_loader
        self._planner = planner
        self._ai_runner = ai_runner
        self._generator_registry = generator_registry or GeneratorRegistry()
        self._generation_cache = generation_cache

    def orchestrate(
        self,
        workspace: WorkspaceConfig,
        profile: AgentProfile,
        source_paths: List[str],
        use_ai_generation: bool = False,
        progress_callback: Optional[Callable[[str, int, int], None]] = None,
    ) -> List[GenerationArtifact]:
        planned_files = self._planner.plan_paths(workspace, source_paths)
        if not planned_files:
            return []
        indexed = {item.source_path: item for item in planned_files}
        max_workers = min(4, max(1, len(planned_files)))
        completed = 0
        artifacts_by_path = {}
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            future_map = {
                executor.submit(
                    self._build_artifact,
                    workspace,
                    profile,
                    indexed[planned.source_path],
                    use_ai_generation,
                ): planned.source_path
                for planned in planned_files
            }
            for future in as_completed(future_map):
                artifact = future.result()
                artifacts_by_path[artifact.source_path] = artifact
                completed += 1
                if progress_callback:
                    progress_callback("Generating tests", completed, len(planned_files))
        return [artifacts_by_path[item.source_path] for item in planned_files]

    def _build_artifact(
        self,
        workspace: WorkspaceConfig,
        profile: AgentProfile,
        planned,
        use_ai_generation: bool,
    ) -> GenerationArtifact:
        analysis = self._analyze(planned.source_path)
        test_plan = self._plan(planned.source_path, planned.test_path, analysis)
        generated = self._generate(
            workspace,
            planned.source_path,
            planned.test_path,
            profile,
            use_ai_generation=use_ai_generation,
        )
        notes = generated.reviewer_notes + self._review(generated.generated_code, test_plan, profile)
        return GenerationArtifact(
            source_path=planned.source_path,
            test_path=planned.test_path,
            generated_code=generated.generated_code,
            reviewer_notes=notes,
            ai_attempted=generated.ai_attempted,
            ai_used=generated.ai_used,
            ai_status=generated.ai_status,
            ai_reason=generated.ai_reason,
            generator_name=generated.generator_name,
            project_type=generated.project_type,
            generator_source=generated.generator_source,
            quality=generated.quality,
            duration_ms=generated.duration_ms,
            cache_hit=generated.cache_hit,
        )

    def analyze_failures(
        self, run_output: str, write_plans, workspace: WorkspaceConfig, profile: AgentProfile
    ) -> List[FailureAnalysisArtifact]:
        failed_lines = [line.strip() for line in run_output.splitlines() if line.strip().startswith("FAILED ")]
        failure_tests = self._extract_failure_tests(failed_lines)
        failure_categories = self._classify_failures(run_output, failed_lines, failure_tests)
        artifacts = []
        for plan in write_plans:
            recommendations = []
            for failure in failed_lines:
                if "ZeroDivision" in failure or "divide by zero" in failure.lower():
                    recommendations.append("Avoid zero values for divisor-like parameters.")
                if "OverflowError" in failure:
                    recommendations.append("Clamp extreme numeric edge cases for exponent-like parameters.")
            llm_context = None
            if failure_tests and self._has_ai_repair_candidates(failure_categories):
                llm_context = self._build_llm_fallback_context(
                    workspace=workspace,
                    profile=profile,
                    source_path=plan.source_path,
                    test_path=plan.test_path,
                    generated_content=plan.generated_content,
                    failure_tests=failure_tests,
                    recommendations=recommendations,
                    failure_categories=failure_categories,
                    run_output=run_output,
                )
            artifacts.append(
                FailureAnalysisArtifact(
                    test_path=plan.test_path,
                    failures=failed_lines,
                    recommendations=recommendations or ["Inspect generated edge cases and tighten parameter values."],
                    failure_tests=failure_tests,
                    llm_fallback_context=llm_context,
                    failure_categories=failure_categories,
                    run_output=run_output,
                )
            )
        return artifacts

    def _analyze(self, source_path: str) -> AnalysisArtifact:
        bundle = self._source_loader.load_file(source_path)
        tree = ast.parse(bundle.source_code)
        imports = []
        for node in tree.body:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                imports.append(ast.unparse(node))
        functions = [func.name for func in parse_functions(bundle.source_code)]
        classes = [cls.name for cls in parse_classes(bundle.source_code)]
        return AnalysisArtifact(
            source_path=source_path,
            source_code=bundle.source_code,
            functions=functions,
            classes=classes,
            imports=imports,
        )

    def _plan(self, source_path: str, test_path: str, analysis: AnalysisArtifact) -> TestPlanArtifact:
        cases = [f"basic:{name}" for name in analysis.functions]
        cases.extend(f"class:{name}" for name in analysis.classes)
        goals = ["function smoke coverage"] if analysis.functions else []
        return TestPlanArtifact(
            source_path=source_path,
            test_path=test_path,
            test_cases=cases,
            coverage_goals=goals,
        )

    def _generate(
        self,
        workspace: WorkspaceConfig,
        source_path: str,
        test_path: str,
        profile: AgentProfile,
        use_ai_generation: bool = False,
    ) -> GenerationArtifact:
        started = time.perf_counter()
        bundle = self._source_loader.load_file(source_path)
        cache_key = self._generation_cache_key(
            workspace=workspace,
            profile=profile,
            source_path=source_path,
            test_path=test_path,
            source_code=bundle.source_code,
            use_ai_generation=use_ai_generation,
        )
        cached = self._load_cached_artifact(cache_key) if cache_key else None
        if cached:
            return GenerationArtifact(
                source_path=source_path,
                test_path=test_path,
                generated_code=cached["generated_code"],
                reviewer_notes=list(cached.get("reviewer_notes", [])),
                ai_attempted=cached.get("ai_attempted"),
                ai_used=cached.get("ai_used"),
                ai_status=cached.get("ai_status", "unknown"),
                ai_reason=cached.get("ai_reason", ""),
                generator_name=cached.get("generator_name", "ast-basic"),
                project_type=cached.get("project_type", "vanilla-python"),
                generator_source=cached.get("generator_source", "cache"),
                quality=cached.get("quality", "basic"),
                duration_ms=float(cached.get("duration_ms", 0.0) or 0.0),
                cache_hit=True,
            )
        generated_suite = self._generator_registry.generate(
            bundle.source_code,
            source_path=source_path,
            workspace_root=workspace.root_path,
            custom_generators=workspace.custom_generators,
        )
        functions = generated_suite.context.functions
        classes = generated_suite.context.classes
        test_code = generated_suite.test_code
        binding = build_source_binding_preamble(
            workspace.root_path,
            source_path,
            test_path,
            functions,
            classes,
            source_code=bundle.source_code,
        )
        reviewer_notes = []
        ai_test_code, ai_attempted, ai_used, ai_status, ai_reason = self._generate_with_ai(
            bundle.source_code,
            workspace,
            profile,
            use_ai_generation=use_ai_generation,
        )
        if ai_test_code:
            test_code = ai_test_code
            reviewer_notes.append("Generated with AI assistance.")
        conftest = generated_suite.conftest_code or (generate_conftest(classes) if classes else "")
        quality = "enhanced" if ai_used or generated_suite.project_type != "vanilla-python" else "basic"
        managed = [MANAGED_HEADER]
        if reviewer_notes:
            managed.extend(f"# {note}" for note in reviewer_notes)
        if binding:
            managed.extend(["", binding.strip()])
        managed.extend(["", test_code.strip()])
        if conftest:
            managed.extend(["", "# Suggested conftest.py content", conftest.strip()])
        managed.extend(["", USER_BLOCK_BEGIN, USER_BLOCK_END, ""])
        artifact = GenerationArtifact(
            source_path=source_path,
            test_path=test_path,
            generated_code="\n".join(managed),
            reviewer_notes=reviewer_notes,
            ai_attempted=ai_attempted,
            ai_used=ai_used,
            ai_status=ai_status,
            ai_reason=ai_reason,
            generator_name=generated_suite.generator_name,
            project_type=generated_suite.project_type,
            generator_source=generated_suite.generator_source,
            quality=quality,
            duration_ms=round((time.perf_counter() - started) * 1000, 3),
            cache_hit=False,
        )
        self._save_cached_artifact(cache_key, artifact)
        return artifact

    def _generation_cache_key(
        self,
        workspace: WorkspaceConfig,
        profile: AgentProfile,
        source_path: str,
        test_path: str,
        source_code: str,
        use_ai_generation: bool,
    ) -> str:
        payload = {
            "workspace_root": workspace.root_path,
            "test_root": workspace.test_root,
            "source_path": os.path.abspath(source_path),
            "test_path": os.path.abspath(test_path),
            "source_hash": hashlib.sha1(source_code.encode("utf-8"), usedforsecurity=False).hexdigest(),
            "profile": profile.name,
            "model": profile.model,
            "roles": profile.roles_enabled,
            "provider": workspace.ai_backend.provider,
            "backend_model": workspace.ai_backend.model,
            "custom_generators": workspace.custom_generators,
            "use_ai_generation": use_ai_generation,
        }
        return hashlib.sha1(json.dumps(payload, sort_keys=True).encode("utf-8"), usedforsecurity=False).hexdigest()

    def _load_cached_artifact(self, cache_key: str) -> Optional[dict]:
        if self._generation_cache is None:
            return None
        return self._generation_cache.load(cache_key)

    def _save_cached_artifact(self, cache_key: str, artifact: GenerationArtifact) -> None:
        if self._generation_cache is None or not cache_key:
            return
        self._generation_cache.save(
            cache_key,
            {
                "generated_code": artifact.generated_code,
                "reviewer_notes": artifact.reviewer_notes,
                "ai_attempted": artifact.ai_attempted,
                "ai_used": artifact.ai_used,
                "ai_status": artifact.ai_status,
                "ai_reason": artifact.ai_reason,
                "generator_name": artifact.generator_name,
                "project_type": artifact.project_type,
                "generator_source": artifact.generator_source,
                "quality": artifact.quality,
                "duration_ms": artifact.duration_ms,
            },
        )

    def _generate_with_ai(
        self,
        source_code: str,
        workspace: WorkspaceConfig,
        profile: AgentProfile,
        use_ai_generation: bool = False,
    ):
        if not use_ai_generation:
            return "", False, False, "skipped", "AI generation was not requested."
        if self._ai_runner is None:
            return "", False, False, "skipped", "AI runner is not configured."
        if "generator" not in profile.roles_enabled:
            return "", False, False, "skipped", "Generator role is disabled for this agent profile."
        try:
            output = self._run_ai_generation(
                source_code,
                workspace=workspace,
                profile=profile,
            ).strip()
        except EnvironmentError as exc:
            reason = "AI backend is not configured."
            if str(exc) and "API_KEY" not in str(exc) and "OLLAMA" not in str(exc).upper():
                reason = "AI environment error; local AST fallback was used."
            return "", True, False, "fallback", reason
        except Exception:
            log.warning("AI generation failed; falling back to local AST generation.", exc_info=True)
            return "", True, False, "fallback", "AI generation failed; local AST fallback was used."
        if not output or output.startswith("# No functions or classes found."):
            return "", True, False, "fallback", "AI returned no usable tests; local AST fallback was used."
        try:
            ast.parse(output)
        except SyntaxError:
            return "", True, False, "fallback", "AI output was invalid Python; local AST fallback was used."
        return output, True, True, "used", "AI output was used for this test file."

    @staticmethod
    def _review(generated_code: str, test_plan: TestPlanArtifact, profile: AgentProfile) -> List[str]:
        notes = []
        if "generator" not in profile.roles_enabled:
            notes.append("Generator role disabled; output is scaffold-only.")
        if not test_plan.test_cases:
            notes.append("No explicit test cases planned; review coverage manually.")
        if "assert result is not None" in generated_code:
            notes.append("Some assertions remain generic and may need tightening.")
        return notes

    @staticmethod
    def _extract_failure_tests(failed_lines: List[str]) -> List[str]:
        names = []
        for line in failed_lines:
            match = re.search(r"::([^\s\[]+)(?:\[[^\]]+\])?\s+-", line)
            if match:
                names.append(match.group(1))
        return names

    @staticmethod
    def _classify_failures(run_output: str, failed_lines: List[str], failure_tests: List[str]) -> List[dict]:
        lines = failed_lines or ([run_output.strip()] if run_output.strip() else [])
        categories = []
        for index, line in enumerate(lines):
            category = AgentOrchestrator._classify_failure_text(line, run_output)
            test_name = failure_tests[index] if index < len(failure_tests) else ""
            categories.append(
                {
                    "test": test_name,
                    "category": category,
                    "summary": line[:500],
                    "ai_repair_candidate": category in AI_REPAIR_ELIGIBLE_CATEGORIES,
                }
            )
        if not categories and run_output:
            category = AgentOrchestrator._classify_failure_text(run_output, run_output)
            categories.append(
                {
                    "test": "",
                    "category": category,
                    "summary": run_output[:500],
                    "ai_repair_candidate": category in AI_REPAIR_ELIGIBLE_CATEGORIES,
                }
            )
        return categories

    @staticmethod
    def _classify_failure_text(summary: str, run_output: str) -> str:
        category = AgentOrchestrator._classify_failure_chunk(summary)
        if category != "unknown":
            return category
        return AgentOrchestrator._classify_failure_chunk(f"{summary}\n{run_output}")

    @staticmethod
    def _classify_failure_chunk(text: str) -> str:
        if re.search(r"\b(NameError|ModuleNotFoundError|ImportError):", text):
            return "missing_import_or_name"
        if "Failed: DID NOT RAISE" in text or "DID NOT RAISE" in text:
            return "wrong_exception_type"
        if "pytest.raises" in text and re.search(
            r"\b(TypeError|ValueError|ZeroDivisionError|RuntimeError|AttributeError|KeyError|IndexError|OverflowError):",
            text,
        ):
            return "wrong_exception_type"
        if "AssertionError" in text:
            return "assertion_mismatch"
        if re.search(
            r"\b(TypeError|ValueError|ZeroDivisionError|RuntimeError|AttributeError|KeyError|IndexError|OverflowError):",
            text,
        ):
            return "runtime_error"
        return "unknown"

    @staticmethod
    def _has_ai_repair_candidates(categories: List[dict]) -> bool:
        return any(item.get("category") in AI_REPAIR_ELIGIBLE_CATEGORIES for item in categories)

    def suggest_ai_repairs(
        self,
        failure_artifacts: List[FailureAnalysisArtifact],
        workspace: WorkspaceConfig,
        profile: AgentProfile,
    ) -> List[dict]:
        if self._ai_runner is None or not (
            hasattr(self._ai_runner, "repair_with_overrides") or hasattr(self._ai_runner, "repair")
        ):
            return []
        suggestions = []
        for failure in failure_artifacts:
            if not self._has_ai_repair_candidates(failure.failure_categories):
                continue
            if not failure.llm_fallback_context:
                continue
            context = self._build_ai_repair_context(failure.llm_fallback_context, failure, workspace, profile)
            try:
                raw_suggestions = self._run_ai_repair(
                    context,
                    workspace=workspace,
                    profile=profile,
                )
            except EnvironmentError as exc:
                log.warning("AI repair unavailable (backend not configured): %s", exc)
                continue
            except Exception:
                log.warning("AI repair failed for a failure artifact; skipping it.", exc_info=True)
                continue
            suggestions.extend(self._normalize_ai_repair_suggestions(raw_suggestions, failure))
        return suggestions

    def _run_ai_generation(self, source_code: str, workspace: WorkspaceConfig, profile: AgentProfile) -> str:
        if hasattr(self._ai_runner, "run_with_overrides"):
            return self._ai_runner.run_with_overrides(
                source_code,
                provider=workspace.ai_backend.provider,
                model=profile.model or workspace.ai_backend.model,
                temperature=profile.temperature,
                max_context=profile.max_context,
                base_url=workspace.ai_backend.base_url,
            )
        return self._ai_runner.run(source_code)

    def _run_ai_repair(self, context: dict, workspace: WorkspaceConfig, profile: AgentProfile):
        if hasattr(self._ai_runner, "repair_with_overrides"):
            return self._ai_runner.repair_with_overrides(
                context,
                provider=workspace.ai_backend.provider,
                model=profile.model or workspace.ai_backend.model,
                temperature=profile.temperature,
                max_context=profile.max_context,
                base_url=workspace.ai_backend.base_url,
            )
        return self._ai_runner.repair(context)

    @staticmethod
    def _build_ai_repair_context(
        context: dict,
        failure: FailureAnalysisArtifact,
        workspace: WorkspaceConfig,
        profile: AgentProfile,
    ) -> dict:
        return {
            "workspace_root": workspace.root_path,
            "model": profile.model,
            "test_path": failure.test_path,
            "failure_categories": failure.failure_categories,
            "failure_tests": context.get("failure_tests", []),
            "traceback": context.get("traceback", ""),
            "actual_expected_summary": context.get("actual_expected_summary", ""),
            "source_snippets": context.get("source_snippets", []),
            "test_snippets": context.get("test_snippets", []),
            "generated_test_metadata": context.get("generated_test_metadata", {}),
            "recommendations": failure.recommendations,
        }

    @staticmethod
    def _normalize_ai_repair_suggestions(raw_suggestions: Any, failure: FailureAnalysisArtifact) -> List[dict]:
        if isinstance(raw_suggestions, dict):
            raw_suggestions = raw_suggestions.get("suggestions", [raw_suggestions])
        if not isinstance(raw_suggestions, list):
            return []
        normalized = []
        for item in raw_suggestions:
            if not isinstance(item, dict):
                continue
            action = item.get("action")
            if action not in AI_REPAIR_ACTIONS:
                action = "needs_human_decision"
            normalized.append(
                {
                    "action": action,
                    "test_path": item.get("test_path") or failure.test_path,
                    "test_name": item.get("test_name") or (failure.failure_tests[0] if failure.failure_tests else ""),
                    "reason": item.get("reason") or item.get("summary") or "",
                    "details": item.get("details") or item.get("suggestion") or "",
                    "confidence": item.get("confidence"),
                }
            )
        return normalized

    def _build_llm_fallback_context(
        self,
        workspace: WorkspaceConfig,
        profile: AgentProfile,
        source_path: str,
        test_path: str,
        generated_content: str,
        failure_tests: List[str],
        recommendations: List[str],
        failure_categories: Optional[List[dict]] = None,
        run_output: str = "",
    ) -> dict:
        source_bundle = self._source_loader.load_file(source_path)
        source_snippets = self._extract_relevant_source_snippets(source_bundle.source_code, failure_tests)
        test_snippets = self._extract_relevant_test_snippets(generated_content, failure_tests)
        context = {
            "source_path": source_path,
            "test_path": test_path,
            "failure_tests": failure_tests,
            "recommendations": recommendations,
            "failure_categories": failure_categories or [],
            "traceback": self._extract_relevant_traceback(run_output, failure_tests),
            "actual_expected_summary": self._extract_actual_expected_summary(run_output),
            "generated_test_metadata": {
                "managed": True,
                "source_path": source_path,
                "test_path": test_path,
            },
            "source_snippets": source_snippets,
            "test_snippets": test_snippets,
            "estimated_input_tokens": 0,
            "expected_output_tokens": profile.output_token_budget,
            "truncated": False,
        }
        context["estimated_input_tokens"] = self._estimate_context_tokens(context)
        while context["estimated_input_tokens"] > profile.input_token_budget:
            if not self._trim_fallback_context(context):
                break
            context["estimated_input_tokens"] = self._estimate_context_tokens(context)
        return context

    def _extract_relevant_source_snippets(self, source_code: str, failure_tests: List[str]) -> List[str]:
        inferred_names = {self._infer_source_name(test_name) for test_name in failure_tests}
        inferred_names.discard("")
        snippets = []
        tree = ast.parse(source_code)
        lines = source_code.splitlines()
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in inferred_names:
                snippets.append("\n".join(lines[node.lineno - 1 : node.end_lineno]))
            elif isinstance(node, ast.ClassDef) and node.name.lower() in inferred_names:
                snippets.append("\n".join(lines[node.lineno - 1 : node.end_lineno]))
        if not snippets:
            snippets.append(source_code[:1200])
        return snippets

    @staticmethod
    def _extract_relevant_traceback(run_output: str, failure_tests: List[str]) -> str:
        if not run_output:
            return ""
        lines = run_output.splitlines()
        wanted = set(failure_tests)
        if not wanted:
            return "\n".join(lines[-80:])
        captured = []
        capture = False
        for line in lines:
            if any(test_name in line for test_name in wanted):
                capture = True
            if capture:
                captured.append(line)
            if capture and line.startswith("FAILED ") and captured:
                break
            if len(captured) >= 120:
                break
        return "\n".join(captured or lines[-80:])

    @staticmethod
    def _extract_actual_expected_summary(run_output: str) -> str:
        if not run_output:
            return ""
        summary_lines = []
        for line in run_output.splitlines():
            stripped = line.strip()
            if (
                "AssertionError" in stripped
                or "E       " in line
                or "DID NOT RAISE" in stripped
                or re.search(r"\b(TypeError|ValueError|ZeroDivisionError|RuntimeError):", stripped)
            ):
                summary_lines.append(stripped)
            if len(summary_lines) >= 20:
                break
        return "\n".join(summary_lines)

    @staticmethod
    def _extract_relevant_test_snippets(generated_content: str, failure_tests: List[str]) -> List[str]:
        tree = ast.parse(generated_content)
        lines = generated_content.splitlines()
        wanted = set(failure_tests)
        snippets = []
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in wanted:
                snippets.append("\n".join(lines[node.lineno - 1 : node.end_lineno]))
        if not snippets:
            snippets.append(generated_content[:1200])
        return snippets

    @staticmethod
    def _infer_source_name(test_name: str) -> str:
        name = test_name
        if name.startswith("test_"):
            name = name[5:]
        for suffix in ("_basic", "_defaults", "_parametrize", "_init"):
            if name.endswith(suffix):
                name = name[: -len(suffix)]
        return name.split("_")[0]

    @staticmethod
    def _estimate_context_tokens(context: dict) -> int:
        parts = [
            context.get("source_path", ""),
            context.get("test_path", ""),
            "\n".join(context.get("failure_tests", [])),
            "\n".join(context.get("recommendations", [])),
            "\n".join(item.get("category", "") for item in context.get("failure_categories", [])),
            context.get("traceback", ""),
            context.get("actual_expected_summary", ""),
            "\n\n".join(context.get("source_snippets", [])),
            "\n\n".join(context.get("test_snippets", [])),
            str(context.get("expected_output_tokens", "")),
        ]
        return max(1, sum(len(part) for part in parts if part) // 4)

    @staticmethod
    def _trim_fallback_context(context: dict) -> bool:
        context["truncated"] = True

        for key in ("traceback", "actual_expected_summary"):
            value = context.get(key, "")
            if len(value) > 80:
                context[key] = value[: max(80, len(value) // 2)]
                return True
            if value:
                context[key] = ""
                return True

        for key in ("test_snippets", "source_snippets"):
            snippets = context.get(key, [])
            if len(snippets) > 1:
                context[key] = snippets[:-1]
                return True

        for key in ("test_snippets", "source_snippets"):
            snippets = context.get(key, [])
            if not snippets:
                continue
            current = snippets[0]
            if len(current) > 80:
                next_length = max(80, len(current) // 2)
                if next_length < len(current):
                    context[key][0] = current[:next_length]
                    return True
            context[key] = []
            return True

        for key in ("recommendations", "failure_tests"):
            items = context.get(key, [])
            if len(items) > 1:
                context[key] = items[:1]
                return True

        for key in ("source_path", "test_path"):
            value = context.get(key, "")
            basename = os.path.basename(value)
            if basename and basename != value:
                context[key] = basename
                return True

        expected_output_tokens = int(context.get("expected_output_tokens", 0) or 0)
        if expected_output_tokens > 32:
            context["expected_output_tokens"] = max(32, expected_output_tokens // 2)
            return True

        return False
