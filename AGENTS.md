# Repository Guidelines

## Project Structure & Module Organization
- `src/` contains the application code. The entry points are `src/main.py` (menu), `src/cli.py` (commands and dashboard) and `src/cron.py` (one scheduled job). All of them work through `src/pipeline.py`.
- `src/classes/` holds the workflows and voices (for example `YouTube.py`, `Twitter.py`, `Tts.py`, `AFM.py`, `Outreach.py`).
- `src/video/` renders the Shorts, `src/web/` is the dashboard (FastAPI, plain JavaScript in `static/`).
- `src/llm_provider.py` and `src/image_provider.py` talk to the text and image services, `src/chatgpt.py` signs in with ChatGPT, `src/storyboard.py` writes the scripts.
- `src/drafts.py`, `src/schedules.py`, `src/accounts.py` and `src/cache.py` store data in `output/` and `.mp/`. `src/config.py` reads `config.json`.
- `CLAUDE.md` describes the architecture in more detail.
- `scripts/` contains helper workflows such as setup, preflight checks, and upload helpers.
- `tests/` contains the pytest suite, one file per module.
- `docs/` contains feature documentation; `assets/` and `fonts/` contain static resources.

## Build, Test, and Development Commands
- `bash scripts/setup_local.sh`: bootstrap local development on macOS and Linux (creates `venv`, installs deps, seeds `config.json`, runs preflight). Needs Python 3.12.
- `source venv/bin/activate && pip install -r requirements.txt`: manual dependency install/update.
- `python scripts/preflight_local.py`: validate local provider/config readiness before running tasks.
- `python src/main.py`: start the menu.
- `python src/cli.py dashboard`: start the dashboard.
- `pip install -r requirements-dev.txt`: install the development tools.
- `ruff check .` and `python -m pytest -n auto --dist worksteal`: lint and test, like the CI does.
- `docker compose up -d --build`: run the dashboard in a container, see `docs/Docker.md`.
- `bash scripts/upload_video.sh`: run direct script-based upload flow from repo root.

## Coding Style & Naming Conventions
- Target Python 3.12 (project requirement in `README.md`). Newer versions do not work.
- Use 4-space indentation and follow existing Python conventions:
  - `snake_case` for functions/variables
  - `PascalCase` for classes
  - `UPPER_SNAKE_CASE` for constants
- Keep new business logic in focused modules under `src/`; keep provider/integration code in `src/classes/`.
- Prefer small, explicit functions. The menu, the command line, schedules and the dashboard must behave the same.
- A new setting needs a default and a getter in `src/config.py`, and an entry in `config.example.json`, `src/web/settings.py` and `docs/Configuration.md`.

## Testing Guidelines
- Minimum validation for changes:
  - Run `ruff check .` and `python -m pytest -n auto --dist worksteal`
  - Run `python scripts/preflight_local.py`
  - Smoke-test impacted flows via `python src/main.py` or `python src/cli.py`
- Add tests for every bug fix to `tests/test_<module>.py`. Prefer real behaviour (tiny videos, local HTML in headless Firefox, a local HTTP or SMTP server) over mocks.
- Tests must never contact real services, OpenAI included (`tests/test_chatgpt.py` has a stand-in), or read the `config.json` of the developer.

## Commit & Pull Request Guidelines
- Follow the existing commit style: imperative summaries like `Fix ...`, `Update ...`, optionally with issue refs (for example `(#128)`).
- Open PRs against `main`.
- Link each PR to an issue, keep scope to one feature/fix, and use a clear title + description.
- Mark not-ready PRs with `WIP` and remove it when ready for review.

## Security & Configuration Tips
- `.mp/chatgpt.json` holds the ChatGPT login. Never log, print or commit tokens, and never send them to the page.
- Treat `config.json` as environment-specific; do not commit real API keys or private profile paths.
- Start from `config.example.json` and prefer environment variables where supported (for example `GEMINI_API_KEY`).
