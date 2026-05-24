# Changelog

All notable changes to this project are documented here. Format inspired by
[Keep a Changelog](https://keepachangelog.com/), versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- **Structured API errors**: all routes return `{error, action, code, details?}`
  with a stable error-code catalogue (`AI_RATE_LIMIT`, `PATH_FORBIDDEN`, …)
- **Debug mode toggle** in Settings UI — exposes tracebacks and AI prompt/response
  details in error toasts. Wired through `set_debug_mode()` so it applies
  immediately without an app restart.
- **AI retry with exponential backoff** (`agent/main.py:_call_with_retry`): 3
  attempts with 1s/2s/4s + jitter, classifies provider errors into stable codes.
- **Improved AI system prompts**: strict output contract, numbered rules,
  few-shot example covering `parametrize` + `pytest.raises`.
- **Rate limiting** (Flask-Limiter): `/run-tests` 20/min,
  `/generate-ai*` 10/min, default 200/min.
- **CSRF/Origin guard**: blocks cross-origin state-changing POSTs.
- **Flow editor** improvements:
  - Pre-run validation (no executable steps, unconnected ports, empty snippets)
  - Keyboard shortcut reference panel (`?` key)
  - Persistent flow library backed by `data/flows.json`
- **GitHub Actions CI/CD**: 4 workflows (tests, ui, lint, security) with
  Python 3.10/3.11/3.12 × ubuntu + macOS matrix.
- **Test coverage**: +43 new tests across `test_new_routes.py`,
  `test_e2e_flows.py`, `test_prompt_quality.py`.
- **Vitest SPA tests** for `flow-parsers.js` (parseRunResult, mergeRunHistory).

### Changed
- Bandit/ruff configured via `pyproject.toml` with grandfather-ignores for
  pervasive existing-code rules (E402, UP006/007/035, B603/B607).
- `src/__init__.py` cleared (had a broken import after a stale merge).

### Fixed
- CSRF guard now passes loopback origins (`127.0.0.1`, `localhost`, `::1`)
  and headerless native pywebview requests.
- `npm ci` → `npm install` in CI workflows to handle lockfile drift gracefully.
- ESLint config scoped to real ES modules (JSX bundle is concat, not modules).
- SHA1 calls used for cache-key fingerprinting now pass `usedforsecurity=False`.

### Security
- Bandit + npm audit run on every push and weekly cron.
- All state-changing endpoints require loopback Origin/Referer.
- System-path denylist on `/api/desktop/open`.
