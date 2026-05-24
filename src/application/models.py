from dataclasses import dataclass, field
from typing import List, Optional

from src.application.ai_policy import AiPolicy


@dataclass(frozen=True)
class SourceBundle:
    source_code: str
    files_scanned: int = 0
    paths: List[str] = field(default_factory=list)
    folder: str = ""


@dataclass(frozen=True)
class GenerationResult:
    test_code: str
    conftest_code: str
    functions_found: int
    classes_found: int
    tests_generated: int
    files_scanned: int = 0
    generator_name: str = "ast-basic"
    project_type: str = "vanilla-python"
    generator_source: str = "builtin"


@dataclass(frozen=True)
class ScanResult:
    count: int


@dataclass(frozen=True)
class RunTestsRequest:
    test_code: str
    source_code: str = ""
    source_folder: str = ""


@dataclass(frozen=True)
class RunResult:
    output: str
    returncode: int
    coverage: Optional[str] = None


@dataclass(frozen=True)
class RecentItem:
    path: str
    type: str


@dataclass(frozen=True)
class SaveSettingsRequest:
    provider: str = ""
    api_key: str = ""
    model: str = ""
    # base_url is per-provider.  Sentinel meaning matches the repository layer:
    #   None   → leave the saved URL untouched
    #   ""     → clear any override (fall back to the default for the provider)
    #   "http…" → store this URL as the override
    base_url: Optional[str] = None
    show_hints: Optional[bool] = None
    debug: Optional[bool] = None
    ai_policy: Optional[AiPolicy] = None


@dataclass(frozen=True)
class SettingsResult:
    saved: bool
    provider: str = "ollama"
    model: str = ""
    api_key_set: bool = False
    openai_api_key_set: bool = False
    openrouter_api_key_set: bool = False
    ollama_api_key_set: bool = False
    base_url: str = ""  # currently-effective base URL for the selected provider
    show_hints: bool = True
    debug: bool = False
    ai_policy: AiPolicy = field(default_factory=AiPolicy)
