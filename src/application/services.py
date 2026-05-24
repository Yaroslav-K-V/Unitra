from typing import List

from src.application.ai_policy import AiPolicy
from src.application.exceptions import ValidationError
from src.application.models import (
    GenerationResult,
    RunResult,
    RunTestsRequest,
    SaveSettingsRequest,
    ScanResult,
    SettingsResult,
)
from src.application.source_utils import count_tests
from src.generator import generate_conftest
from src.generator_plugins import GeneratorRegistry
from src.parser import parse_classes, parse_functions


class GenerationService:
    def __init__(self, source_loader, generator_registry=None):
        self._source_loader = source_loader
        self._generator_registry = generator_registry or GeneratorRegistry()

    def generate_from_code(self, code: str) -> GenerationResult:
        return self._generate(code, files_scanned=0)

    def generate_from_paths(self, paths: List[str]) -> GenerationResult:
        bundle = self._source_loader.load_paths(paths)
        return self._generate(bundle.source_code, files_scanned=bundle.files_scanned)

    def generate_from_folder(self, folder: str) -> GenerationResult:
        bundle = self._source_loader.load_folder(folder, include_tests=False)
        return self._generate(bundle.source_code, files_scanned=bundle.files_scanned)

    def scan_count(self, folder: str) -> ScanResult:
        return ScanResult(count=self._source_loader.count_python_files(folder, include_tests=False))

    def _generate(self, source_code: str, files_scanned: int) -> GenerationResult:
        try:
            generated_suite = self._generator_registry.generate(source_code)
        except SyntaxError as exc:
            raise ValidationError(f"SyntaxError: {exc.msg} (line {exc.lineno})") from exc
        functions = generated_suite.context.functions
        classes = generated_suite.context.classes
        conftest_code = generated_suite.conftest_code or (generate_conftest(classes) if classes else "")
        return GenerationResult(
            test_code=generated_suite.test_code,
            conftest_code=conftest_code,
            functions_found=len(functions),
            classes_found=len(classes),
            tests_generated=count_tests(generated_suite.test_code),
            files_scanned=files_scanned,
            generator_name=generated_suite.generator_name,
            project_type=generated_suite.project_type,
            generator_source=generated_suite.generator_source,
        )


class AiGenerationService:
    def __init__(self, source_loader, ai_runner):
        self._source_loader = source_loader
        self._ai_runner = ai_runner

    def generate_from_code(self, code: str) -> GenerationResult:
        return self._generate(code)

    def generate_from_paths(self, paths: List[str]) -> GenerationResult:
        bundle = self._source_loader.load_paths(paths)
        return self._generate(bundle.source_code, bundle.files_scanned)

    def generate_from_file(self, path: str) -> GenerationResult:
        bundle = self._source_loader.load_file(path)
        return self._generate(bundle.source_code, bundle.files_scanned)

    def generate_from_folder(self, folder: str) -> GenerationResult:
        bundle = self._source_loader.load_folder(folder, include_tests=True)
        return self._generate(bundle.source_code, bundle.files_scanned)

    def stream_from_code(self, code: str):
        return self._ai_runner.stream(code)

    def _generate(self, source_code: str, files_scanned: int = 0) -> GenerationResult:
        try:
            functions = parse_functions(source_code)
            classes = parse_classes(source_code)
        except SyntaxError as exc:
            raise ValidationError(f"SyntaxError: {exc.msg} (line {exc.lineno})") from exc
        test_code = self._ai_runner.run(source_code)
        conftest_code = generate_conftest(classes) if classes else ""
        return GenerationResult(
            test_code=test_code,
            conftest_code=conftest_code,
            functions_found=len(functions),
            classes_found=len(classes),
            tests_generated=count_tests(test_code),
            files_scanned=files_scanned,
        )


class TestRunService:
    def __init__(self, source_loader, test_executor):
        self._source_loader = source_loader
        self._test_executor = test_executor

    def run_tests(self, request: RunTestsRequest) -> RunResult:
        if not request.test_code:
            raise ValidationError("No test code provided")

        source_code = request.source_code
        work_dir = request.source_folder or None
        if not source_code and work_dir:
            bundle = self._source_loader.load_folder(work_dir, include_tests=False, definitions_only_mode=True)
            source_code = bundle.source_code

        full_code = (source_code + "\n\n" + request.test_code) if source_code else request.test_code
        return self._test_executor.run(full_code=full_code, work_dir=work_dir)

    def run_multiple(self, modules: List[str], work_dir: str = "") -> RunResult:
        if not modules:
            raise ValidationError("No test code provided")
        return self._test_executor.run_multiple(modules=modules, work_dir=work_dir or None)


class RecentService:
    def __init__(self, repository):
        self._repository = repository

    def list_recent(self):
        return self._repository.list_items()

    def add_recent(self, path: str) -> None:
        if path:
            self._repository.add_item(path)


class SettingsService:
    def __init__(self, repository):
        self._repository = repository

    def load_settings(self) -> SettingsResult:
        loaded = self._repository.load()
        return self._to_result(loaded, saved=False)

    def save_settings(self, request: SaveSettingsRequest) -> SettingsResult:
        # Provider-specific credential validation: missing required credential =
        # ValidationError surfaced as a structured error by the app-level handler.
        self._validate_credentials(request)
        saved = self._repository.save(
            provider=request.provider,
            api_key=request.api_key,
            model=request.model,
            base_url=request.base_url,
            show_hints=request.show_hints,
            debug=request.debug,
            ai_policy=request.ai_policy,
        )
        return self._to_result(saved, saved=True, fallback_model=request.model)

    # ── helpers ──

    def _to_result(self, loaded: dict, *, saved: bool, fallback_model: str = "") -> SettingsResult:
        provider = str(loaded.get("AI_PROVIDER", "ollama") or "ollama")
        openai_api_key_set = bool(loaded.get("OPENAI_API_KEY") or loaded.get("API_KEY"))
        openrouter_api_key_set = bool(loaded.get("OPENROUTER_API_KEY"))
        ollama_api_key_set = bool(loaded.get("OLLAMA_API_KEY")) or provider == "ollama"
        return SettingsResult(
            saved=saved,
            provider=provider,
            model=loaded.get("OPENAI_MODEL", fallback_model),
            api_key_set=(
                openrouter_api_key_set
                if provider == "openrouter"
                else ollama_api_key_set
                if provider == "ollama"
                else openai_api_key_set
            ),
            openai_api_key_set=openai_api_key_set,
            openrouter_api_key_set=openrouter_api_key_set,
            ollama_api_key_set=ollama_api_key_set,
            base_url=str(loaded.get("ACTIVE_BASE_URL", "") or ""),
            show_hints=loaded.get("SHOW_HINTS", "1") != "0",
            debug=loaded.get("DEBUG", "0") == "1",
            ai_policy=AiPolicy.from_dict(loaded.get("ai_policy", {})),
        )

    def _validate_credentials(self, request: SaveSettingsRequest) -> None:
        """Reject saves that would leave a remote provider unusable.

        Rules:
          - OpenAI / OpenRouter: API key must be set OR already on file in .env.
          - Ollama: no key required, but if base_url is supplied it must be a URL.
        """
        provider = (request.provider or "").strip().lower()
        if provider in ("openai", "openrouter"):
            already_set_keys = self._repository.load()
            already_set = bool(
                already_set_keys.get("OPENROUTER_API_KEY")
                if provider == "openrouter"
                else already_set_keys.get("OPENAI_API_KEY") or already_set_keys.get("API_KEY")
            )
            if not request.api_key and not already_set:
                raise ValidationError(
                    f"{provider.title()} requires an API key.  Paste a key in the API key field before saving."
                )
        # None = "leave alone"; "" = "clear"; non-empty = must be http(s).
        if request.base_url and not (request.base_url.startswith("http://") or request.base_url.startswith("https://")):
            raise ValidationError(f"Base URL must start with http:// or https:// (got {request.base_url!r}).")
