# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

MoneyPrinterV2 (MPV2) is a Python 3.12 application that automates four online workflows:
1. **YouTube Shorts**: generate a video (script, images, voice, captions, render), keep it as a draft, upload it via Selenium
2. **Twitter/X Bot**: generate and publish posts via Selenium
3. **Affiliate Marketing**: scrape Amazon product info, generate a pitch, share it on Twitter
4. **Local Business Outreach**: scrape Google Maps (Go binary), find emails on the websites, send them a message via SMTP after confirmation

It has a menu, a command line and a local web dashboard. Affiliate Marketing and Outreach only run from the menu.

## Commands

```bash
# First-time setup
cp config.example.json config.json   # then fill in values
python3.12 -m venv venv && source venv/bin/activate   # 3.13+ does not work (KittenTTS)
pip install -r requirements.txt -r requirements-dev.txt

# Or, on macOS and Linux (without the development tools)
bash scripts/setup_local.sh

# Check Python, packages, configuration and the selected services
python scripts/preflight_local.py

# Run
python src/main.py             # menu
python src/cli.py dashboard    # web dashboard on http://127.0.0.1:8765
python src/cli.py --help       # single commands

# Before every commit. CI (.github/workflows/ci.yml) runs the same
ruff check .
python -m pytest -n auto --dist worksteal
```

Running a file in `src/` puts `src/` on `sys.path`, so all imports use bare module names (`from config import get_verbose`, not `from src.config import ...`).

## Architecture

### Entry points
- `src/main.py`: the interactive menu
- `src/cli.py`: commands without questions, JSON output with `--json`, exit codes in its docstring
- `src/cron.py`: one job without questions, started by the scheduler as a subprocess: `python src/cron.py <youtube|twitter> <account_id> [model]` or `python src/cron.py schedule <schedule_id> [model]`
- `python -m hosted` (`src/hosted/`): the server for many users, see `docs/Hosting.md`
- `src/web/server.py`: the dashboard (FastAPI and uvicorn, plain JavaScript modules in `src/web/static/`, no build step)

All of them generate and publish through **`src/pipeline.py`** (`create_short`, `publish_draft`, `generate_tweet`, `publish_tweet`, `run_schedule`). Put new behaviour there and not into one of the entry points.

### Providers
Chosen by a string in `config.json`:

| Category | Config key | Options |
|---|---|---|
| Text | `llm_provider` | `ollama`, `chatgpt`, `openai`, `openrouter`, `groq`, `custom` |
| Images | `image_provider` | `gemini`, `openai`, `pexels` |
| Voice | `tts_provider` | `kitten` (English only), `edge`, `openai`, `auto` |
| Speech recognition | `stt_provider` | `local_whisper`, `third_party_assemblyai` |

### Key modules
- **`src/llm_provider.py`**: `generate_text()` and `generate_json()` for all text providers. Raise `LLMError`, never return an empty text
- **`src/chatgpt.py`**: signs in with ChatGPT and writes texts with the plan of the user, like OpenAI documents it for [open source apps](https://developers.openai.com/siwc/token-sharing-open-source). Only the Responses API with `store: false` and `stream: true` is allowed, without parameters like `temperature`, and no images or voices. A refresh token works once, so tokens are only read and renewed inside `_Store`, which locks `.mp/chatgpt.json`. Tokens must never end up in messages, logs or the page
- **`src/image_provider.py`**: `generate_image()` for all image providers. **`src/api_client.py`** sends the requests of both, with retries and errors that never contain the key
- **`src/storyboard.py`**: everything that is written for a video (topic, script, scenes with image prompts, title, description, tags) and when each scene is spoken
- **`src/classes/YouTube.py`**: the steps from the topic to the video file
- **`src/classes/Tts.py`**: the voices. Some report when each word is spoken, for the others Whisper or AssemblyAI finds out
- **`src/video/`**: the renderer. Pillow moves the camera over the images, FFmpeg (from `imageio-ffmpeg`) draws the captions, mixes the sound and encodes. Styles are in `captions.py`
- **`src/youtube_studio.py`** uploads to YouTube Studio, **`src/classes/Twitter.py`** writes and publishes posts, **`src/browser.py`** starts and stops Firefox
- **`src/drafts.py`**: finished videos in `output/<id>/` (`video.mp4`, `thumbnail.jpg`, `draft.json`), with the status `draft`, `publishing`, `published` or `failed`. The entry points change texts with `edit_draft()`, which refuses uploaded drafts. `scheduler.recover_drafts()` marks drafts of a crashed process as `failed`
- **`src/schedules.py`**: the saved schedules and their next run. **`src/scheduler.py`** runs them in a background thread, and `exclusive_work()` lets only one process generate or publish at a time
- **`src/accounts.py`** checks and changes accounts, **`src/cache.py`** stores them, **`src/locks.py`** has the locks between processes, **`src/contacts.py`** remembers who was contacted by the outreach and who opted out
- **`src/config.py`**: `DEFAULTS` and one getter per value. `load_config()` is cached until `config.json` changes
- **`src/web/`**: `security.py` decides which requests are answered, `jobs.py` runs the slow work in one thread, `settings.py` describes the settings page

### Data
State is in `.mp/` as JSON files (`youtube.json`, `twitter.json`, `afm.json`, `schedules.json`, `outreach.json`, and `chatgpt.json` with the ChatGPT login), written atomically and under a file lock. `.mp/` also holds temporary files. Their names start with the process ID, and `rem_temp_files()` only removes those of the current process and files older than a day, because other processes may be working.

### Browser automation
Selenium 4 uses Firefox profiles in which the user is already logged in. MPV2 never logs in. The browser starts only when something is uploaded or posted. If a click may have published something, the code never tries again by itself, and for YouTube the error contains `CHECK_STUDIO_MESSAGE`. A YouTube account may have no profile, `accounts.check_firefox_access()` checks it before publishing.

### Schedules
They run only while the menu, the dashboard or `cli.py schedule run` is open. Of several open processes, one starts the jobs.

### Dashboard design
Neutral and quiet: the videos are the only colour, each page has one filled button, green and red only say how something went. Colours, radii and shadows are variables at the top of `css/app.css`, with a light and a dark set (the dark one is there twice, for the system and for the switch). The policy of the page forbids inline styles and other servers. Look at changes in both themes, at 1600 and at 390 pixels.

### Dashboard security
It can publish and it stores API keys. Every request must name this computer in its `Host` header, and changes need the token of the page. Secrets are never sent to the page. Another host than the local one needs a `dashboard_password` with at least 12 characters. Do not weaken this for Docker or tests.

### Hosted version
`src/hosted/` runs the same dashboard for many users who sign up by email. `server.py` finds the user of a request, `workspace.py` opens one `Dashboard` per user, `render.py` runs `worker.py` as a subprocess, one video at a time for everybody, `store.py` keeps the users in SQLite and `limits.py` what the operator sets.
- Every user has a folder like a local installation. All paths go through `config.get_data_dir()`, which `use_data_dir()` sets per request. In the hosted version it raises an error without a user, so that nothing is ever read from the wrong folder. Never build a path from `ROOT_DIR` for something that belongs to a user, and start threads with the current context
- `config.is_hosted()` turns off everything that reaches into the server: Firefox, publishing, schedules, own server addresses, Ollama, the usual API keys from the environment. New settings do not appear there until they are in `HOSTED_KEYS`
- Strangers use it. Check a limit and use it up in one step (`Store.reserve()`, `Dashboard.adding`), never let the service of one user hold a thread or the render slot, and limit everything that works without a login
- Nothing is published there: no posts for X, no X accounts, no word about uploading. An account is called a channel on its pages
- `config.get_included_services()` replaces the services and keys of the users with those of the operator (`MPV2_OPENROUTER_API_KEY`, `MPV2_PEXELS_API_KEY`). Without them, users bring their own keys, so pages need both versions (`state.hosted.is_included`, and `<!--included-->` or `<!--own keys-->` on the landing page). These keys only go to the worker. Its errors are logged and never shown
- `storage.py` keeps the finished videos in a bucket (R2), signed without an SDK. The disk is the fallback: a video that is still there is served from there, `Workspaces.tidy()` moves it later and deletes what belongs to no draft
- `billing.py` sells the subscription with Stripe. Events only say that something changed, the state always comes from a request to Stripe. The account of the operator sells other things too: ignore everything without our `mpv2_site`, and never touch it. Whoever cannot use the server anymore must not go on paying (`Billing.end()`)
- `landing/` is the page for visitors at `/`, the app is at `/app`. `js/press.js` is the scene, `js/ink.js` the shader that draws a note, `js/path.js` the way of the paper around the cylinders, `js/main.js` connects scrolling and typing with it. The same policy applies: no inline scripts or styles, no other servers. Check it at 1600 and 390 pixels, without WebGL and with reduced motion
- `/start` is for new users if the operator has keys: `start.py` has the routes, `landing/js/start.js` the questions, `js/mint.js` the paper and the roller, `js/player.js` plays the preview. `src/previews.py` stores what is finished so far (one per user), `create_short()` with the same topic makes the video of it. It has to work without WebGL and with a server that has reached its limits
- ChatGPT plans are not available there. OpenAI only allows them in apps that run on the computer of the user

## Adding a setting

Every setting needs: an entry in `DEFAULTS` and a getter in `src/config.py`, the same default in `config.example.json`, a field in `src/web/settings.py`, a row in `docs/Configuration.md` and a test in `tests/test_config.py`. New keys are optional, so that old config files keep working.

## Tests

`tests/` has one file per module. Prefer real behaviour (tiny videos, local HTML in headless Firefox, local HTTP and SMTP servers) over mocks. Tests never contact real services and never read or write the `config.json`, `.mp/` or `output/` of the developer.

## Contributing

PRs go against `main`. One feature/fix per PR. Open an issue first. Use `WIP` label for in-progress PRs.
