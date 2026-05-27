"""WorkspaceJobService — run jobs, fix failures, write managed test files."""

import ast
import os
import re
import subprocess
import sys
import time
from dataclasses import replace
from typing import Callable, List, Optional

from src.application.ai_policy import AiPolicy
from src.application.exceptions import ValidationError
from src.application.models import RunResult, RunTestsRequest
from src.application.workspace_models import (
    AgentProfile,
    FailureAnalysisArtifact,
    JobDefinition,
    JobRunResult,
    TestTarget,
    WorkspaceConfig,
)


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

from src.application._workspace_common import (
    FailureFixTransformer,
    _NO_REPAIR_VALUE,
    build_source_binding_preamble,  # noqa: F401 — re-exported via workspace_services barrel
)
from src.application.agent_orchestrator import AgentOrchestrator


class WorkspaceJobService:
    def __init__(
        self,
        workspace_repository,
        job_repository,
        agent_repository,
        run_history_repository,
        source_loader,
        planner,
        writer,
        orchestrator,
        test_runner,
        global_ai_policy: Optional[AiPolicy] = None,
    ):
        self._workspace_repository = workspace_repository
        self._job_repository = job_repository
        self._agent_repository = agent_repository
        self._run_history_repository = run_history_repository
        self._source_loader = source_loader
        self._planner = planner
        self._writer = writer
        self._orchestrator = orchestrator
        self._test_runner = test_runner
        self._global_ai_policy = global_ai_policy or AiPolicy()
        self._preview_cache = {}

    def list_jobs(self) -> List[str]:
        return self._job_repository.list_names()

    def run_job(
        self,
        name: str,
        target_value: str = "",
        output_policy: str = "",
        use_ai_generation: bool = False,
        use_ai_repair: bool = False,
    ) -> JobRunResult:
        job = self._job_repository.load(name)
        if target_value or output_policy or use_ai_generation or use_ai_repair:
            job = JobDefinition(
                name=job.name,
                mode=job.mode,
                target_scope=job.target_scope,
                target_value=target_value or job.target_value,
                output_policy=output_policy or job.output_policy,
                run_pytest_args=job.run_pytest_args,
                coverage=job.coverage,
                timeout=job.timeout,
                agent_profile=job.agent_profile,
                use_ai_generation=use_ai_generation,
                use_ai_repair=use_ai_repair,
            )
        return self.execute(job)

    def execute(self, job: JobDefinition) -> JobRunResult:
        return self.execute_with_progress(job)

    def execute_with_progress(
        self,
        job: JobDefinition,
        progress_callback: Optional[Callable[[dict], None]] = None,
    ) -> JobRunResult:
        started = time.perf_counter()
        workspace = self._workspace_repository.load_config()
        profile = self._agent_repository.load(job.agent_profile)
        effective_ai_policy = workspace.ai_policy.effective(self._global_ai_policy)
        self._emit_progress(
            progress_callback, stage="prepare", progress=8, message="Loaded workspace and agent profile."
        )
        self._validate_ai_generation_request(job, effective_ai_policy)
        self._validate_ai_repair_request(job, effective_ai_policy)
        source_paths = self._resolve_target_paths(
            workspace,
            TestTarget(
                scope=job.target_scope,
                workspace_root=workspace.root_path,
                folder=job.target_value if job.target_scope == "folder" else "",
                paths=[path for path in job.target_value.split(",") if path] if job.target_scope == "files" else [],
            ),
        )
        self._emit_progress(
            progress_callback,
            stage="scan",
            progress=18,
            message=f"Resolved {len(source_paths)} source file(s).",
            total_files=len(source_paths),
        )

        should_write = job.output_policy in {"write", "write-run"}
        if job.mode in {"generate-and-run", "fix-failed-tests"}:
            should_write = True
        planned_files = []
        written = []

        preview_cached = False
        if job.mode != "run-tests":
            planned_lookup = {item.source_path: item for item in self._planner.plan_paths(workspace, source_paths)}
            preview_key = self._preview_cache_key(
                job, workspace, profile, source_paths, list(planned_lookup.values()), effective_ai_policy
            )
            if preview_key:
                cached = self._preview_cache.get(preview_key)
                if cached is not None:
                    planned_files, written = cached
                    preview_cached = True
            if not preview_cached:
                self._emit_progress(
                    progress_callback, stage="generate", progress=28, message="Generating managed tests."
                )
                artifacts = self._orchestrator.orchestrate(
                    workspace,
                    profile,
                    source_paths,
                    use_ai_generation=job.use_ai_generation,
                    progress_callback=lambda label, done, total: self._emit_progress(
                        progress_callback,
                        stage="generate",
                        progress=28 + int((done / max(total, 1)) * 44),
                        message=f"{label}: {done}/{total} file(s).",
                        total_files=total,
                        completed_files=done,
                    ),
                )
                for artifact in artifacts:
                    planned_files.append(
                        self._planner.build_write_plan(
                            planned_lookup[artifact.source_path],
                            artifact.generated_code,
                            ai_attempted=artifact.ai_attempted,
                            ai_used=artifact.ai_used,
                            ai_status=artifact.ai_status,
                            ai_reason=artifact.ai_reason,
                            generator_name=artifact.generator_name,
                            project_type=artifact.project_type,
                            generator_source=artifact.generator_source,
                            quality=artifact.quality,
                            duration_ms=artifact.duration_ms,
                            cache_hit=artifact.cache_hit,
                        )
                    )
                written = self._writer.apply(planned_files, write=should_write)
                if preview_key:
                    self._preview_cache[preview_key] = (
                        tuple(planned_files),
                        tuple(written),
                    )
        if job.mode == "run-tests":
            written = []
        elif should_write and preview_cached:
            written = self._writer.apply(planned_files, write=True)
        if planned_files:
            self._emit_progress(
                progress_callback,
                stage="preview",
                progress=76 if should_write else 84,
                message="Prepared diff preview and managed write plans.",
                planned_files=len(planned_files),
            )

        run_output = ""
        run_returncode = None
        run_coverage = None
        llm_fallback_contexts = []
        failure_categories = []
        ai_repair_suggestions = []
        ai_repair_requested = bool(job.use_ai_repair)
        ai_repair_used = False
        ai_repair_status = "skipped"
        ai_repair_reason = "AI repair was not needed."

        if job.mode in {"run-tests", "generate-and-run", "fix-failed-tests"}:
            self._emit_progress(progress_callback, stage="run", progress=88, message="Running tests.")
            if job.mode == "run-tests":
                run_result = self._run_workspace_tests(workspace, job)
            else:
                run_result = self._run_generated_tests(planned_files, workspace, job)
            run_output = run_result.output
            run_returncode = run_result.returncode
            run_coverage = run_result.coverage

            if job.mode == "fix-failed-tests" and run_returncode:
                failure_artifacts = self._orchestrator.analyze_failures(run_output, planned_files, workspace, profile)
                failure_categories = self._collect_failure_categories(failure_artifacts)
                ai_repair_suggestions, ai_repair_used, ai_repair_status, ai_repair_reason = (
                    self._maybe_suggest_ai_repairs(
                        job,
                        effective_ai_policy,
                        failure_artifacts,
                        workspace,
                        profile,
                    )
                )
                augmented = []
                for plan, failure in zip(planned_files, failure_artifacts):
                    fixed_content = self._apply_failure_fixes(plan.generated_content, failure)
                    advisory = "\n".join(f"# NOTE: {item}" for item in failure.recommendations)
                    augmented.append(
                        replace(
                            plan,
                            generated_content=fixed_content.rstrip() + "\n\n" + advisory + "\n",
                        )
                    )
                    if failure.llm_fallback_context:
                        llm_fallback_contexts.append(failure.llm_fallback_context)
                planned_files = augmented
                written = self._writer.apply(planned_files, write=True)
                rerun = self._run_generated_tests(planned_files, workspace, job)
                run_output = rerun.output
                run_returncode = rerun.returncode
                run_coverage = rerun.coverage

        generator_breakdown = self._generator_breakdown(planned_files)
        result = JobRunResult(
            job_name=job.name,
            mode=job.mode,
            target_scope=job.target_scope,
            planned_files=planned_files,
            written_files=written,
            run_output=run_output,
            run_returncode=run_returncode,
            run_coverage=run_coverage,
            llm_fallback_contexts=llm_fallback_contexts,
            failure_categories=failure_categories,
            ai_repair_suggestions=ai_repair_suggestions,
            ai_repair_requested=ai_repair_requested,
            ai_repair_used=ai_repair_used,
            ai_repair_status=ai_repair_status,
            ai_repair_reason=ai_repair_reason,
            generated_tests_count=len(planned_files),
            total_duration_ms=round((time.perf_counter() - started) * 1000, 3),
            cache_hits=sum(1 for item in planned_files if item.cache_hit),
            generator_breakdown=generator_breakdown,
        )
        history_id = self._run_history_repository.save(result)
        final_result = JobRunResult(
            job_name=result.job_name,
            mode=result.mode,
            target_scope=result.target_scope,
            planned_files=result.planned_files,
            written_files=result.written_files,
            run_output=result.run_output,
            run_returncode=result.run_returncode,
            run_coverage=result.run_coverage,
            llm_fallback_contexts=result.llm_fallback_contexts,
            failure_categories=result.failure_categories,
            ai_repair_suggestions=result.ai_repair_suggestions,
            ai_repair_requested=result.ai_repair_requested,
            ai_repair_used=result.ai_repair_used,
            ai_repair_status=result.ai_repair_status,
            ai_repair_reason=result.ai_repair_reason,
            history_id=history_id,
            generated_tests_count=result.generated_tests_count,
            total_duration_ms=result.total_duration_ms,
            cache_hits=result.cache_hits,
            generator_breakdown=result.generator_breakdown,
        )
        self._emit_progress(
            progress_callback,
            stage="done",
            progress=100,
            message="Workspace job finished.",
            history_id=history_id,
            generated_tests_count=final_result.generated_tests_count,
        )
        return final_result

    def generate_tests(self, target: TestTarget, write: bool, use_ai_generation: bool = False) -> JobRunResult:
        job = JobDefinition(
            name="ad-hoc-generate",
            mode="generate-tests",
            target_scope=target.scope,
            target_value=self._target_value(target),
            output_policy="write" if write else "preview",
            use_ai_generation=use_ai_generation,
        )
        return self.execute(job)

    def update_tests(self, target: TestTarget, write: bool, use_ai_generation: bool = False) -> JobRunResult:
        job = JobDefinition(
            name="ad-hoc-update",
            mode="update-tests",
            target_scope=target.scope,
            target_value=self._target_value(target),
            output_policy="write" if write else "preview",
            use_ai_generation=use_ai_generation,
        )
        return self.execute(job)

    def fix_failed_tests(
        self,
        target: TestTarget,
        write: bool,
        use_ai_generation: bool = False,
        use_ai_repair: bool = False,
    ) -> JobRunResult:
        job = JobDefinition(
            name="ad-hoc-fix",
            mode="fix-failed-tests",
            target_scope=target.scope,
            target_value=self._target_value(target),
            output_policy="write" if write else "preview",
            use_ai_generation=use_ai_generation,
            use_ai_repair=use_ai_repair,
        )
        return self.execute(job)

    def run_tests(self, pytest_args: Optional[List[str]] = None, timeout: Optional[int] = None) -> JobRunResult:
        workspace = self._workspace_repository.load_config()
        job = JobDefinition(
            name="ad-hoc-run-tests",
            mode="run-tests",
            target_scope="repo",
            output_policy="preview",
            run_pytest_args=pytest_args or workspace.preferred_pytest_args,
            timeout=timeout or 30,
        )
        return self.execute(job)

    def _run_generated_tests(self, plans, workspace: WorkspaceConfig, job: JobDefinition) -> RunResult:
        if not plans:
            raise ValidationError("No test files were planned for this target")
        modules = []
        for plan in plans:
            source_code = self._source_loader.load_file(plan.source_path).source_code
            modules.append(source_code.rstrip() + "\n\n" + plan.generated_content.lstrip())
        if hasattr(self._test_runner, "run_multiple"):
            return self._test_runner.run_multiple(modules=modules, work_dir=workspace.root_path)
        return self._test_runner.run_tests(RunTestsRequest(test_code="\n\n".join(modules)))

    def _run_workspace_tests(self, workspace: WorkspaceConfig, job: JobDefinition) -> RunResult:
        args = [sys.executable, "-m", "pytest"] + (job.run_pytest_args or workspace.preferred_pytest_args)
        result = subprocess.run(
            args,
            capture_output=True,
            text=True,
            cwd=workspace.root_path,
            timeout=job.timeout,
        )
        output = result.stdout + result.stderr
        coverage = None
        for line in output.splitlines():
            if line.strip().startswith("TOTAL"):
                parts = line.split()
                if parts:
                    coverage = parts[-1]
        return RunResult(output=output, returncode=result.returncode, coverage=coverage)

    def _resolve_target_paths(self, workspace: WorkspaceConfig, target: TestTarget) -> List[str]:
        if target.scope == "repo":
            return self._source_loader.list_python_files(workspace.root_path, include_tests=False)
        if target.scope == "folder":
            return self._source_loader.list_python_files(target.folder, include_tests=False)
        if target.scope == "files":
            return sorted(os.path.abspath(path) for path in target.paths)
        if target.scope == "changed":
            return self._changed_python_files(workspace.root_path)
        raise ValidationError(f"Unsupported target scope: {target.scope}")

    @staticmethod
    def _changed_python_files(workspace_root: str) -> List[str]:
        result = subprocess.run(
            ["git", "diff", "--name-only", "HEAD"],
            capture_output=True,
            text=True,
            cwd=workspace_root,
        )
        paths = []
        for line in result.stdout.splitlines():
            if line.endswith(".py") and not os.path.basename(line).startswith("test_"):
                paths.append(os.path.abspath(os.path.join(workspace_root, line)))
        return sorted(paths)

    @staticmethod
    def _target_value(target: TestTarget) -> str:
        if target.scope == "folder":
            return target.folder
        if target.scope == "files":
            return ",".join(target.paths)
        return ""

    @staticmethod
    def _validate_ai_generation_request(job: JobDefinition, policy: AiPolicy) -> None:
        if not job.use_ai_generation:
            return
        if policy.ai_generation != "ask":
            raise ValidationError("AI generation is disabled by policy for this workspace.")

    @staticmethod
    def _validate_ai_repair_request(job: JobDefinition, policy: AiPolicy) -> None:
        if not job.use_ai_repair:
            return
        if policy.ai_repair == "off":
            raise ValidationError("AI repair is disabled by policy for this workspace.")

    @staticmethod
    def _collect_failure_categories(failure_artifacts: List[FailureAnalysisArtifact]) -> List[dict]:
        seen = set()
        categories = []
        for artifact in failure_artifacts:
            for item in artifact.failure_categories:
                key = (item.get("test", ""), item.get("category", ""), item.get("summary", ""))
                if key in seen:
                    continue
                seen.add(key)
                categories.append(item)
        return categories

    def _maybe_suggest_ai_repairs(
        self,
        job: JobDefinition,
        policy: AiPolicy,
        failure_artifacts: List[FailureAnalysisArtifact],
        workspace: WorkspaceConfig,
        profile: AgentProfile,
    ):
        has_candidates = any(
            AgentOrchestrator._has_ai_repair_candidates(artifact.failure_categories) for artifact in failure_artifacts
        )
        if not has_candidates:
            return [], False, "skipped", "No AI repair candidates were found."
        if policy.ai_repair == "off":
            return [], False, "blocked", "AI repair is disabled by policy for this workspace."
        if policy.ai_repair == "ask" and not job.use_ai_repair:
            return [], False, "skipped", "AI repair is available but was not requested."
        if policy.ai_repair not in {"ask", "auto"}:
            return [], False, "skipped", "AI repair policy does not allow this flow."

        suggestions = self._orchestrator.suggest_ai_repairs(failure_artifacts, workspace, profile)
        if suggestions:
            return suggestions, True, "used", "AI repair suggestions were generated."
        return [], False, "fallback", "AI repair could not produce suggestions; local repair guidance was used."

    def _preview_cache_key(
        self,
        job: JobDefinition,
        workspace: WorkspaceConfig,
        profile: AgentProfile,
        source_paths: List[str],
        planned_files,
        effective_ai_policy: AiPolicy,
    ) -> Optional[tuple]:
        if job.mode not in {"generate-tests", "update-tests"} or job.output_policy != "preview":
            return None
        source_state = tuple(self._path_signature(path) for path in source_paths)
        test_state = tuple(self._path_signature(item.test_path) for item in planned_files)
        profile_state = (
            profile.name,
            profile.model,
            tuple(profile.roles_enabled),
            profile.input_token_budget,
            profile.output_token_budget,
            profile.failure_mode,
        )
        workspace_state = (
            workspace.root_path,
            workspace.test_root,
            workspace.test_path_strategy,
            workspace.naming_strategy,
            tuple(workspace.source_include),
            tuple(workspace.source_exclude),
            workspace.selected_agent_profile,
            workspace.ai_policy.inherit,
            workspace.ai_policy.ai_generation,
            workspace.ai_policy.ai_repair,
            workspace.ai_policy.ai_explain,
        )
        return (
            job.mode,
            job.target_scope,
            job.target_value,
            job.use_ai_generation,
            job.use_ai_repair,
            tuple(effective_ai_policy.to_dict().items()),
            workspace_state,
            profile_state,
            source_state,
            test_state,
        )

    @staticmethod
    def _path_signature(path: str):
        absolute = os.path.abspath(path)
        if not os.path.exists(absolute):
            return absolute, None, None
        stat = os.stat(absolute)
        return absolute, stat.st_mtime_ns, stat.st_size

    @staticmethod
    def _generator_breakdown(planned_files) -> List[dict]:
        summary = {}
        for item in planned_files:
            key = (item.generator_name, item.project_type, item.quality)
            payload = summary.setdefault(
                key,
                {
                    "generator_name": item.generator_name,
                    "project_type": item.project_type,
                    "quality": item.quality,
                    "files": 0,
                    "cache_hits": 0,
                    "duration_ms": 0.0,
                },
            )
            payload["files"] += 1
            payload["cache_hits"] += 1 if item.cache_hit else 0
            payload["duration_ms"] += float(item.duration_ms or 0.0)
        return list(summary.values())

    @staticmethod
    def _emit_progress(progress_callback: Optional[Callable[[dict], None]], **payload) -> None:
        if progress_callback is None:
            return
        progress_callback(payload)

    @staticmethod
    def _apply_failure_fixes(content: str, failure: FailureAnalysisArtifact) -> str:
        tree = ast.parse(content)
        specs = WorkspaceJobService._parse_failure_specs(failure)
        lines = content.splitlines()
        replacements = []
        for node in tree.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if not WorkspaceJobService._matches_failure_test(node.name, failure.failure_tests):
                continue
            transformer = FailureFixTransformer(
                avoid_zero=any(
                    "Avoid zero values for divisor-like parameters." in item for item in failure.recommendations
                ),
                clamp_extremes=any(
                    "Clamp extreme numeric edge cases for exponent-like parameters." in item
                    for item in failure.recommendations
                ),
                failure_specs=[spec for spec in specs if spec["test"] == node.name],
            )
            updated_node = ast.fix_missing_locations(transformer.visit(ast.fix_missing_locations(node)))
            replacement = ast.unparse(updated_node).splitlines()
            start_line = node.decorator_list[0].lineno - 1 if node.decorator_list else node.lineno - 1
            replacements.append((start_line, node.end_lineno, replacement))

        if not replacements:
            return content

        for start, end, replacement in sorted(replacements, reverse=True):
            lines[start:end] = replacement
        return "\n".join(lines).rstrip() + "\n"

    @staticmethod
    def _matches_failure_test(candidate_name: str, failure_tests: List[str]) -> bool:
        if candidate_name in failure_tests:
            return True
        candidate_core = AgentOrchestrator._infer_source_name(candidate_name)
        for failure_name in failure_tests:
            if candidate_name.startswith(failure_name):
                return True
            if candidate_core and candidate_core == AgentOrchestrator._infer_source_name(failure_name):
                return True
        return False

    @staticmethod
    def _parse_failure_specs(failure: FailureAnalysisArtifact) -> List[dict]:
        specs = []
        output = failure.run_output or "\n".join(failure.failures)
        for line in failure.failures:
            match = re.search(r"::(?P<test>[^\s\[]+)(?:\[(?P<params>[^\]]+)\])?(?:\s+-\s+(?P<reason>.*))?", line)
            if not match:
                continue
            test_name = match.group("test")
            reason = match.group("reason") or ""
            chunk = WorkspaceJobService._failure_chunk(output, test_name, match.group("params") or "")
            combined = "\n".join(part for part in (reason, chunk) if part)
            specs.append(
                {
                    "test": test_name,
                    "params": match.group("params") or "",
                    "reason": reason,
                    "chunk": chunk,
                    "category": AgentOrchestrator._classify_failure_text(reason or line, combined),
                    "actual_literal": WorkspaceJobService._extract_assert_actual_literal(combined),
                    "exception_name": WorkspaceJobService._extract_exception_name(combined),
                    "did_not_raise": "DID NOT RAISE" in combined,
                }
            )
        return specs

    @staticmethod
    def _failure_chunk(output: str, test_name: str, params: str) -> str:
        if not output:
            return ""
        lines = output.splitlines()
        needle = f"{test_name}[{params}]" if params else test_name
        start = 0
        for index, line in enumerate(lines):
            if needle in line or test_name in line:
                start = index
                break
        end = min(len(lines), start + 120)
        for index in range(start + 1, len(lines)):
            line = lines[index]
            if line.startswith("FAILED ") and test_name not in line:
                end = index
                break
            if line.startswith("________________") and index > start + 3:
                end = index
                break
        return "\n".join(lines[start:end])

    @staticmethod
    def _extract_assert_actual_literal(text: str):
        for line in text.splitlines():
            match = re.search(r"assert\s+(.+?)\s+==\s+(.+)", line.strip())
            if not match:
                continue
            actual_text = match.group(1).strip()
            try:
                return ast.literal_eval(actual_text)
            except (ValueError, SyntaxError):
                if actual_text == "None":
                    return None
        return _NO_REPAIR_VALUE

    @staticmethod
    def _extract_exception_name(text: str) -> str:
        for line in text.splitlines():
            if "DID NOT RAISE" in line:
                continue
            match = _EXCEPTION_NAME_PATTERN.search(line)
            if match:
                return match.group(1).split(".")[-1]
        return ""
