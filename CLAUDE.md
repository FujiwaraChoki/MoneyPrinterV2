# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

MoneyPrinterV2 (MPV2) is a Python 3.12 CLI tool that automates four online workflows:
1. **YouTube Shorts** — generate video (LLM script → TTS → images → MoviePy composite) and upload via Selenium
2. **Twitter/X Bot** — generate and post tweets via Selenium
3. **Affiliate Marketing** — scrape Amazon product info, generate pitch, share on Twitter
4. **Local Business Outreach** — scrape Google Maps (Go binary), find emails on their websites, send cold outreach via SMTP after confirmation

There is no web UI, no REST API, no CI, and no linting config. Tests are in `tests/` (pytest).

## Running the Application

```bash
# First-time setup
cp config.example.json config.json   # then fill in values
python3.12 -m venv venv && source venv/bin/activate   # 3.13+ does not work (KittenTTS)
pip install -r requirements.txt

# Or, on macOS and Linux: does all of the above, and fills in an empty Firefox profile and Ollama model
bash scripts/setup_local.sh

# Preflight check (Python version, packages, config, Ollama)
python scripts/preflight_local.py

# Run
python src/main.py

# Tests
pip install -r requirements-dev.txt
python -m pytest tests
```

`python src/main.py` adds `src/` to `sys.path`, so all imports use bare module names (e.g., `from config import *`, not `from src.config import *`).

## Architecture

### Entry Points
- `src/main.py` — interactive menu loop (primary)
- `src/cron.py` — non-interactive runner invoked by the scheduler as a subprocess: `python src/cron.py <platform> <account_uuid> [ollama_model]`

### Provider Pattern
Two service categories use a string-based dispatch pattern configured in `config.json`:

| Category | Config key | Options |
|---|---|---|
| LLM | `ollama_model` | Ollama (via `ollama` Python SDK). If empty, user picks from available models at startup. |
| Image gen | — | `nanobanana2` (Gemini image API) |
| STT | `stt_provider` | `local_whisper`, `third_party_assemblyai` |

LLM always uses the local Ollama server. Image generation always uses Nano Banana 2.

### Key Modules
- **`src/llm_provider.py`** — unified `generate_text(prompt)` function using the Ollama Python SDK. Raises `LLMError`, never returns an empty string
- **`src/config.py`** — `load_config()` (cached until `config.json` changes) and one getter function per value, with defaults for missing keys. `ROOT_DIR` = project root, derived from `__file__`
- **`src/cache.py`** — JSON file persistence in `.mp/` directory (accounts, videos, posts, products), written atomically
- **`src/browser.py`** — `create_firefox(profile_path)` and `quit_browser(browser)`, used by all Selenium code. Raises `BrowserError`
- **`src/scheduler.py`** — runs the scheduled jobs in a background thread, one at a time and never together with a menu action (`exclusive_work()`)
- **`src/output.py`** — moves finished videos to `output/`
- **`src/constants.py`** — menu strings, Selenium selectors (YouTube Studio, X.com, Amazon)
- **`src/classes/YouTube.py`** — most complex class; full pipeline: topic → script → metadata → image prompts → images → TTS → subtitles → MoviePy combine → Selenium upload
- **`src/classes/Twitter.py`** — Selenium automation against x.com
- **`src/classes/AFM.py`** — Amazon scraping + LLM pitch generation
- **`src/classes/Outreach.py`** — Google Maps scraper (requires Go) + email sending via smtplib
- **`src/classes/Tts.py`** — KittenTTS wrapper

### Data Storage
All persistent state lives in `.mp/` at the project root as JSON files (`youtube.json`, `twitter.json`, `afm.json`). This directory also serves as scratch space for temporary WAV, PNG, SRT, and MP4 files — their names start with the process ID, and `rem_temp_files()` only removes those of the current process and files older than a day, because other processes may be generating a video. Finished videos are moved to `output/`.

### Browser Automation
Selenium 4 uses pre-authenticated Firefox profiles (never handles login), and Selenium Manager finds geckodriver. The browser starts lazily, only when something is uploaded or posted. The profile path is stored per-account in the cache JSON and also in `config.json` as a default.

### CRON Scheduling
Uses Python's `schedule` library (in-process, not OS cron), so jobs only run while the app is open. A scheduled job runs `src/cron.py` in a subprocess, with the same Python interpreter and in its own process group: Ctrl+C in the menu does not reach it, `scheduler.abort()` stops it when the app exits.

## Configuration

All config lives in `config.json` at the project root. See `config.example.json` for the full template and `docs/Configuration.md` for reference. Key external dependencies to configure:
- **Firefox profile** — must be pre-logged-in to target platforms (`firefox_profile`)
- **Ollama** — for LLM text generation (via `ollama` Python SDK)
- **Nano Banana 2** — for image generation (Gemini image API)
- **Go** — only needed for Outreach (Google Maps scraper)

## Contributing

PRs go against `main`. One feature/fix per PR. Open an issue first. Use `WIP` label for in-progress PRs.
