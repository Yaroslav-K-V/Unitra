# Unitra

Local-first Python test tooling with three frontends sharing one backend:

- **Desktop app** — React SPA flow editor + pywebview + Flask
- **CLI** — automation and CI-friendly workflows
- **TUI** — keyboard-first terminal UI built with Textual

Unitra generates pytest tests from AST analysis, executes them locally, and optionally uses AI for generation and repair. The flow editor lets you visually compose multi-step test pipelines.

---

## Quick Start

```bash
git clone https://github.com/Yaroslav-K-V/Unitra.git
cd Unitra
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install -e .
cp .env.example .env      # configure your AI backend
unitra doctor             # verify dependencies
python app.py             # launch desktop app
```

CLI-only quickstart:

```bash
pip install -e .
unitra workspace init --root .
unitra test generate --root . --repo --dry-run
unitra test run --root . -q
```

---

## Why Unitra

- **Local-first** — source files and test results never leave your machine
- **Visual flow editor** — drag-and-drop pipeline builder with triggers, sources, process nodes, and outputs
- **Shared backend** — Desktop, CLI, and TUI all talk to the same Flask API
- **AST generator** — works without AI
- **Optional AI** — LLM-assisted generation and failure repair (Ollama by default)
- **Workspace-aware** — managed test writing, run history, and guided flows

---

## Modes

### Desktop — Flow Editor

The main UI is a canvas-based flow editor. Drag steps from the sidebar, connect ports, and hit **Run flow** (⌘↵).

| Key | Action |
|---|---|
| `?` | Keyboard shortcuts reference |
| `⌘K` | Command palette — add any step type |
| `⌘Z / ⌘⇧Z` | Undo / Redo |
| `Delete` | Remove selected step(s) |
| `Space` | Pan mode |
| `+` / `-` | Zoom in / out |
| `0` | Reset zoom |

Node categories: **Triggers** · **Sources** · **Processing** · **Branches** · **Outputs** · **Notes**

The flow library (left panel) persists flows to `data/flows.json` and syncs with `localStorage`.

### Quick

Paste a snippet, open a file, generate tests, then copy or run them inline.

### Workspace

Initialize a repo, preview managed changes, write tests, run jobs, and inspect run history.

### CLI

Use Unitra in scripts, local automation, and pre-commit hooks.

### Console

Navigate the same workspace logic through a keyboard-first terminal UI (Textual).

---

## Install

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install -e .          # installs the `unitra` CLI entry-point
```

Linux desktop extra packages:

```bash
sudo apt-get install python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-webkit2-4.0
```

---

## AI Backends

### Default: local Ollama

```bash
ollama pull llama3.2                # matches the default in .env.example
# or:  ollama pull qwen2.5-coder     # often better for test generation
unitra doctor
```

`.env` defaults:

```env
AI_PROVIDER=ollama
AI_MODEL=llama3.2
OLLAMA_BASE_URL=http://localhost:11434/v1/
```

### Remote providers (OpenAI / OpenRouter)

```bash
# OpenAI — GPT-5.4 family or o-series reasoning
unitra settings set --provider openai     --model gpt-5.4-mini             --api-key "$OPENAI_API_KEY"
unitra settings set --provider openai     --model o4-mini                  --api-key "$OPENAI_API_KEY"

# OpenRouter — single key, access to many vendors
unitra settings set --provider openrouter --model anthropic/claude-sonnet-4.5  --api-key "$OPENROUTER_API_KEY"
unitra settings set --provider openrouter --model google/gemini-2.5-pro        --api-key "$OPENROUTER_API_KEY"
```

---

## Workspace Configuration

Each initialized repo gets `.unitra/unitra.toml`:

```toml
[workspace]
root_path = "/path/to/repo"
source_include = ["**/*.py"]
source_exclude = ["tests/**", ".venv/**"]

[output]
test_root = "tests/unit"
test_path_strategy = "mirror"
naming_strategy = "test_{module}.py"

[run]
preferred_pytest_args = ["-q"]

[ai_policy]
ai_generation = "off"
ai_repair = "ask"

[ai_backend]
provider = "ollama"
model = "llama3.2"
base_url = "http://localhost:11434/v1/"
```

---

## Useful Commands

```bash
# Doctor and validation
unitra doctor
unitra workspace validate --root .

# Generate and run
unitra generate --code "def add(a, b): return a + b"
unitra generate-ai --code "def divide(a, b): return a / b"
unitra run-tests --test-code "def test_smoke(): assert True"

# Workspace flows
unitra workspace init --root /path/to/repo
unitra --json workspace status --root /path/to/repo
unitra test generate --root /path/to/repo --repo --dry-run
unitra test update --root /path/to/repo --changed --write
unitra test fix-failures --root /path/to/repo --use-ai --use-ai-repair
unitra runs list --root /path/to/repo
unitra console --root /path/to/repo

# Settings
unitra settings show
unitra settings set --provider ollama --model qwen2.5-coder:7b
```

---

## Development

### Python tests

```bash
python3 -m pytest tests/          # full suite
python3 -m pytest tests/test_services.py tests/test_cli.py -q
```

### SPA (UI) tests

```bash
npm install
npm run test:ui           # Vitest — flow-parsers, mergeRunHistory
npm run test:ui:watch     # watch mode
```

### Build the UI bundle

```bash
npm run build:ui          # dev build → static/ui/dist/bundle.js
npm run build:ui:prod     # minified production build
npm run check:ui          # verify bundle is up to date
```

### Lint

```bash
ruff check .              # Python linter
ruff format .             # Python formatter
npm run lint:js           # ESLint on ES-module JS files
```

### Pre-commit

```bash
pip install -e ".[dev]"
pre-commit install
pre-commit run --all-files
```

---

## CI/CD

Four GitHub Actions workflows run on every push and PR to `main`:

| Workflow | What it checks |
|---|---|
| `tests.yml` | pytest across Python 3.10 / 3.11 / 3.12 × ubuntu + macOS (3 shards × 6 = 18 jobs) |
| `ui.yml` | Vitest SPA tests + esbuild compile check |
| `lint.yml` | ruff check · ESLint |
| `security.yml` | Bandit (Python) · npm audit · weekly cron scan |

---

## Project Layout

```text
app.py                    desktop app entrypoint
cli.py                    CLI entry-point shim
routes/                   Flask API blueprints
  _errors.py              shared error handlers (JSON + UI pages)
  _security.py            CSRF/Origin guard (before_request)
  _limiter.py             Flask-Limiter shared instance
  _observability.py       request id + structured logging helpers
  ai_diagnostics.py       AI backend diagnostics endpoints
  desktop.py              desktop-specific endpoints (open in Finder, tasks)
  onboarding.py           onboarding helpers and UX endpoints
  pages.py                HTML pages (desktop shell + SPA loader)
  generate.py             test generation endpoints
  runner.py               /run-tests endpoint
  flow_library.py         /api/flows — persistent flow library
  flow_history.py         /api/flow-history — run history
  workspace.py            workspace management endpoints
src/                      core Python: CLI, TUI, services, infrastructure
  cli.py                  argparse CLI commands
  parser.py               AST parser (parse_functions, parse_classes)
  generator.py            template-based test generator
  application/            services, models, exceptions, AI policy
  infrastructure/         repositories, executors, file I/O
  tui/                    Textual TUI app and screens
agent/                    optional AI runner entrypoint
static/ui/                React SPA source
  flow-app.jsx            main flow editor component
  flow-canvas.jsx         SVG canvas, nodes, edges, lasso
  flow-inspector.jsx      node settings side panel
  flow-library.jsx        library panel (saved flows)
  flow-parsers.js         parseRunResult + mergeRunHistory (also tested via Vitest)
  build.mjs               esbuild concat bundler
  dist/                   built bundle (gitignored)
templates/                Jinja2 HTML templates
tests/                    Python test suite
  spa/                    Vitest JS test suite
data/                     runtime data (flows.json, run history) — gitignored
```

---

## Security

See [SECURITY.md](SECURITY.md) for the full policy.

### Key Points
- All state-changing API endpoints require `Origin` or `Referer` to be a loopback address (CSRF guard)
- Rate limiting: `/run-tests` 20 req/min · generation endpoints 10 req/min
- **Secret scanning**: Gitleaks runs on every commit (pre-commit) and in CI
- Python security: Bandit + `pip-audit` on every push
- JS dependencies: `npm audit` (high/critical) on every push

**Never commit real API keys.** Use `.env.example` as a template only. Both `.env*` and `data/` are gitignored.

---

## License

MIT
