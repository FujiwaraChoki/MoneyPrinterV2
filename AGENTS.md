# Repository Guidelines

## Project Structure & Module Organization
- `src/` contains the application code. Use `src/main.py` as the interactive entrypoint.
- `src/classes/` holds provider-specific components (for example `YouTube.py`, `Twitter.py`, `Tts.py`, `AFM.py`, `Outreach.py`).
- Shared utilities and configuration live in modules like `src/config.py`, `src/utils.py`, `src/cache.py`, and `src/constants.py`. `src/scheduler.py` runs the scheduled jobs, `src/output.py` keeps finished videos in `output/`.
- `scripts/` contains helper workflows such as setup, preflight checks, and upload helpers.
- `tests/` contains the pytest suite, one file per module.
- `docs/` contains feature documentation; `assets/` and `fonts/` contain static resources.

## Build, Test, and Development Commands
- `bash scripts/setup_local.sh`: bootstrap local development on macOS and Linux (creates `venv`, installs deps, seeds `config.json`, runs preflight). Needs Python 3.12.
- `source venv/bin/activate && pip install -r requirements.txt`: manual dependency install/update.
- `python scripts/preflight_local.py`: validate local provider/config readiness before running tasks.
- `python src/main.py`: start the CLI app.
- `pip install -r requirements-dev.txt && python -m pytest tests`: run the tests.
- `bash scripts/upload_video.sh`: run direct script-based upload flow from repo root.

## Coding Style & Naming Conventions
- Target Python 3.12 (project requirement in `README.md`). Newer versions do not work.
- Use 4-space indentation and follow existing Python conventions:
  - `snake_case` for functions/variables
  - `PascalCase` for classes
  - `UPPER_SNAKE_CASE` for constants
- Keep new business logic in focused modules under `src/`; keep provider/integration code in `src/classes/`.
- Prefer small, explicit functions and preserve existing CLI-first behavior.

## Testing Guidelines
- Minimum validation for changes:
  - Run `python -m pytest tests`
  - Run `python scripts/preflight_local.py`
  - Smoke-test impacted flows via `python src/main.py`
- Add tests for every bug fix to `tests/test_<module>.py`. Prefer real behaviour (MoviePy, local HTML in headless Firefox, a local HTTP or SMTP server) over mocks.
- Tests must never contact real services or read the `config.json` of the developer.

## Commit & Pull Request Guidelines
- Follow the existing commit style: imperative summaries like `Fix ...`, `Update ...`, optionally with issue refs (for example `(#128)`).
- Open PRs against `main`.
- Link each PR to an issue, keep scope to one feature/fix, and use a clear title + description.
- Mark not-ready PRs with `WIP` and remove it when ready for review.

## Security & Configuration Tips
- Treat `config.json` as environment-specific; do not commit real API keys or private profile paths.
- Start from `config.example.json` and prefer environment variables where supported (for example `GEMINI_API_KEY`).
