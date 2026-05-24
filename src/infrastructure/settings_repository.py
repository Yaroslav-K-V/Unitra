import json
import pathlib
from typing import Dict, Optional

from src.application.ai_policy import AiPolicy


# Default endpoint for each provider.  Used when the user hasn't supplied a
# base_url and there's no value in .env yet.  Centralised here so the UI,
# backend service, and tests all agree on what "no override" means.
DEFAULT_BASE_URLS = {
    "ollama": "http://localhost:11434/v1/",
    "openai": "",  # empty → langchain uses its built-in default
    "openrouter": "https://openrouter.ai/api/v1",
}


def _base_url_env_key(provider: str) -> str:
    return {
        "ollama": "OLLAMA_BASE_URL",
        "openai": "OPENAI_BASE_URL",
        "openrouter": "OPENROUTER_BASE_URL",
    }[provider]


class EnvSettingsRepository:
    def __init__(self, env_path: str, default_model: str, settings_path: str = ""):
        self._env_path = pathlib.Path(env_path)
        self._default_model = default_model
        self._settings_path = (
            pathlib.Path(settings_path) if settings_path else self._env_path.parent / "data" / "settings.json"
        )

    def save(
        self,
        provider: str = "",
        api_key: str = "",
        model: str = "",
        base_url: Optional[str] = None,
        show_hints=None,
        debug=None,
        ai_policy: Optional[AiPolicy] = None,
    ) -> Dict[str, object]:
        """Persist any non-None fields.

        Sentinels:
          - ``base_url=None``       → leave existing URL alone
          - ``base_url=""``         → clear the override for this provider
          - ``base_url="http://…"`` → write the override into .env
        """
        existing = self._load_env()
        provider_name = self._normalize_provider(provider or self.load().get("AI_PROVIDER", "ollama"))

        env_dirty = False
        if api_key:
            if provider_name == "openrouter":
                existing["OPENROUTER_API_KEY"] = api_key
            elif provider_name == "ollama":
                existing["OLLAMA_API_KEY"] = api_key
            else:
                existing["OPENAI_API_KEY"] = api_key
                # Preserve the legacy name for older code paths and existing installs.
                existing["API_KEY"] = api_key
            env_dirty = True

        if base_url is not None:
            url = base_url.strip()
            if url:
                existing[_base_url_env_key(provider_name)] = url
            else:
                existing.pop(_base_url_env_key(provider_name), None)
            env_dirty = True

        if env_dirty:
            self._write_env(existing)

        settings = self._load_settings()
        if provider:
            settings["provider"] = provider_name
        if model:
            settings["model"] = model
        if show_hints is not None:
            settings["show_hints"] = bool(show_hints)
        if debug is not None:
            settings["debug"] = bool(debug)
        if ai_policy is not None:
            current_policy = AiPolicy.from_dict(self.load().get("ai_policy", {}))
            settings["ai_policy"] = AiPolicy.from_dict(ai_policy.to_dict(), base=current_policy).to_dict()
        if provider or model or show_hints is not None or debug is not None or ai_policy is not None:
            self._write_settings(settings)
        return self.load()

    def load(self) -> Dict[str, object]:
        env = self._load_env()
        settings = self._load_settings()
        provider = self._normalize_provider(settings.get("provider") or env.get("AI_PROVIDER") or "ollama")
        model = str(
            settings.get("model")
            or env.get("AI_MODEL")
            or env.get("OPENAI_MODEL")
            or env.get("OLLAMA_MODEL")
            or self._default_model
        )
        show_hints = bool(settings["show_hints"]) if "show_hints" in settings else env.get("SHOW_HINTS", "1") != "0"
        debug = bool(settings.get("debug", False))
        policy = AiPolicy.from_dict(settings.get("ai_policy", {}))

        # Effective base URL for the active provider: env override → default.
        active_base_url = env.get(_base_url_env_key(provider), "") or DEFAULT_BASE_URLS.get(provider, "")

        return {
            "AI_PROVIDER": provider,
            "API_KEY": env.get("API_KEY", ""),
            "OPENAI_API_KEY": env.get("OPENAI_API_KEY", env.get("API_KEY", "")),
            "OPENROUTER_API_KEY": env.get("OPENROUTER_API_KEY", ""),
            "OLLAMA_API_KEY": env.get("OLLAMA_API_KEY", ""),
            "OPENAI_BASE_URL": env.get("OPENAI_BASE_URL", ""),
            "OPENROUTER_BASE_URL": env.get("OPENROUTER_BASE_URL", ""),
            "OLLAMA_BASE_URL": env.get("OLLAMA_BASE_URL", ""),
            "ACTIVE_BASE_URL": active_base_url,
            "OPENAI_MODEL": model,
            "SHOW_HINTS": "1" if show_hints else "0",
            "DEBUG": "1" if debug else "0",
            "ai_policy": policy.to_dict(),
        }

    @staticmethod
    def _normalize_provider(provider: object) -> str:
        value = str(provider or "").strip().lower()
        if value in {"ollama", "openai", "openrouter"}:
            return value
        return "ollama"

    def _load_env(self) -> Dict[str, str]:
        if not self._env_path.exists():
            return {}
        existing: Dict[str, str] = {}
        for line in self._env_path.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.startswith("#"):
                key, _, value = line.partition("=")
                existing[key.strip()] = value.strip()
        return existing

    def _write_env(self, values: Dict[str, str]) -> None:
        self._env_path.parent.mkdir(parents=True, exist_ok=True)
        self._env_path.write_text(
            "\n".join(f"{key}={value}" for key, value in values.items()) + "\n",
            encoding="utf-8",
        )

    def _load_settings(self) -> Dict[str, object]:
        if not self._settings_path.exists():
            return {}
        payload = json.loads(self._settings_path.read_text(encoding="utf-8"))
        return payload if isinstance(payload, dict) else {}

    def _write_settings(self, values: Dict[str, object]) -> None:
        self._settings_path.parent.mkdir(parents=True, exist_ok=True)
        self._settings_path.write_text(json.dumps(values, indent=2, sort_keys=True) + "\n", encoding="utf-8")
