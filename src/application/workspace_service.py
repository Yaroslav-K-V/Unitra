"""WorkspaceService — read/write .unitra/* metadata, agent profiles, AI policy."""

import os
import re
from dataclasses import replace
from typing import List, Optional

from src.application.ai_policy import AiPolicy, WorkspaceAiPolicy
from src.application.exceptions import ValidationError
from src.application.workspace_models import (
    AgentProfile,
    JobDefinition,
    WorkspaceConfig,
    WorkspaceStatus,
)
from src.generator_plugins import GeneratorRegistry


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

from src.application._workspace_common import build_source_binding_preamble  # noqa: F401


class WorkspaceService:
    def __init__(
        self,
        repository,
        job_repository,
        agent_repository,
        run_history_repository=None,
        generator_registry=None,
    ):
        self._repository = repository
        self._job_repository = job_repository
        self._agent_repository = agent_repository
        self._run_history_repository = run_history_repository
        self._generator_registry = generator_registry or GeneratorRegistry()

    def init_workspace(self, root_path: str) -> WorkspaceConfig:
        config = WorkspaceConfig(root_path=os.path.abspath(root_path))
        self._repository.init_workspace(config)
        self._agent_repository.ensure_default()
        for job in self._default_jobs():
            self._job_repository.save(job)
        return config

    def status(self) -> WorkspaceStatus:
        config = self._repository.load_config()
        return WorkspaceStatus(
            config=config,
            jobs=self._job_repository.list_names(),
            agent_profiles=self._agent_repository.list_names(),
            recent_runs=self._repository.list_recent_run_ids(),
        )

    def active_agent_profile(self) -> AgentProfile:
        config = self._repository.load_config()
        return self._agent_repository.load(config.selected_agent_profile)

    def ai_policy_state(self, global_policy: AiPolicy) -> dict:
        config = self._repository.load_config()
        effective = config.ai_policy.effective(global_policy)
        return {
            "effective_ai_policy": effective,
            "global_ai_policy": global_policy,
            "workspace_ai_policy": config.ai_policy,
            "ai_policy_source": config.ai_policy.source(),
        }

    def save_ai_backend(self, provider: str, model: str, base_url: str = "") -> dict:
        from src.application.workspace_models import AiBackendConfig

        normalized_provider = provider.strip().lower() or "ollama"
        backend = AiBackendConfig(
            provider=normalized_provider,
            model=model.strip() or "llama3.2",
            base_url=base_url.strip() or ("http://localhost:11434/v1/" if normalized_provider == "ollama" else ""),
        )
        self._repository.save_ai_backend(backend)
        return {"provider": backend.provider, "model": backend.model, "base_url": backend.base_url}

    def save_ai_policy(self, global_policy: AiPolicy, inherit: bool, policy_values: Optional[dict] = None) -> dict:
        current = self._repository.load_config().ai_policy
        base = global_policy if current.inherit else current.policy
        policy = AiPolicy.from_dict(policy_values or {}, base=base)
        workspace_policy = WorkspaceAiPolicy(
            inherit=inherit,
            ai_generation=policy.ai_generation,
            ai_repair=policy.ai_repair,
            ai_explain=policy.ai_explain,
        )
        self._repository.save_ai_policy(workspace_policy)
        return self.ai_policy_state(global_policy)

    def validate(self) -> WorkspaceStatus:
        return self.status()

    def list_agent_profiles(self) -> List[AgentProfile]:
        return self._agent_repository.list_profiles()

    def get_agent_profile(self, name: str) -> AgentProfile:
        return self._agent_repository.load(name)

    def list_jobs(self) -> List[JobDefinition]:
        return self._job_repository.list_jobs()

    def get_job(self, name: str) -> JobDefinition:
        return self._job_repository.load(name)

    def list_runs(self, limit: int = 20) -> List[str]:
        if self._run_history_repository is None:
            return []
        return self._run_history_repository.list_ids(limit=limit)

    def get_run(self, history_id: str) -> dict:
        if self._run_history_repository is None:
            raise ValidationError("Run history is not configured")
        return self._run_history_repository.load(history_id)

    def list_generators(self) -> List[dict]:
        config = self._repository.load_config()
        descriptors = self._generator_registry.describe(custom_generators=config.custom_generators)
        return [
            {
                "name": item.name,
                "project_type": item.project_type,
                "source": item.source,
                "priority": item.priority,
                "factory": item.factory,
                "loaded": item.loaded,
                "error": item.error,
            }
            for item in descriptors
        ]

    def register_generator(self, factory_path: str) -> WorkspaceConfig:
        if not factory_path.strip():
            raise ValidationError("Generator factory path is required.")
        self._generator_registry.validate_custom_generator(factory_path)
        config = self._repository.load_config()
        generators = list(config.custom_generators)
        if factory_path not in generators:
            generators.append(factory_path)
        updated = replace(config, custom_generators=generators)
        self._repository.save_config(updated)
        return updated

    def unregister_generator(self, factory_path: str) -> WorkspaceConfig:
        config = self._repository.load_config()
        generators = [item for item in config.custom_generators if item != factory_path]
        updated = replace(config, custom_generators=generators)
        self._repository.save_config(updated)
        return updated

    @staticmethod
    def _default_jobs() -> List[JobDefinition]:
        return [
            JobDefinition(name="generate-tests", mode="generate-tests", target_scope="repo", output_policy="preview"),
            JobDefinition(name="update-tests", mode="update-tests", target_scope="repo", output_policy="write"),
            JobDefinition(name="run-tests", mode="run-tests", target_scope="repo", output_policy="preview"),
            JobDefinition(name="generate-and-run", mode="generate-and-run", target_scope="repo", output_policy="write"),
            JobDefinition(name="fix-failed-tests", mode="fix-failed-tests", target_scope="repo", output_policy="write"),
        ]
