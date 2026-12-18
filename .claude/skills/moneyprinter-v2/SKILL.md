---
name: moneyprinter-v2
description: Operate MoneyPrinterV2 (MPV2) from the command line - set it up, check readiness, manage YouTube/Twitter accounts and Amazon affiliate products, generate YouTube Shorts (LLM script + Nano Banana 2 images + KittenTTS voice + Whisper subtitles), upload them, cross-post via Post Bridge, and post tweets. Use when the user asks to make or upload a Short, post to X/Twitter, add an MPV2 account, configure config.json, or debug an MPV2 run.
---

# MoneyPrinterV2 skill

MPV2's own entry point (`python src/main.py`) is an interactive menu that blocks on `input()`.
**Do not drive it from an agent.** Use the non-interactive CLI `scripts/mpv2_cli.py`, which
calls the same classes (`YouTube`, `Twitter`, `TTS`, cache, Post Bridge) one command at a time
and ends every command with a parseable line: `MPV2_RESULT {json}`.

Always run commands from the project root, inside the venv:

```bash
source venv/bin/activate
```

## 1. Setup (once)

1. Python 3.12. Create the venv and install: `python -m venv venv && source venv/bin/activate && pip install -r requirements.txt`
   (on macOS `bash scripts/setup_local.sh` does it all and seeds `config.json`).
2. `cp config.example.json config.json` if it doesn't exist. Fields that matter (see `docs/Configuration.md`):
   - `ollama_base_url`, `ollama_model` - a model already pulled in Ollama (`ollama pull llama3.2:3b`).
   - `nanobanana2_api_key` - Gemini API key, or leave blank and export `GEMINI_API_KEY`.
   - `imagemagick_path` - e.g. `/usr/bin/convert` or the `magick` binary.
   - `firefox_profile` - a Firefox profile directory **already logged in** to YouTube / X. MPV2 never logs in.
   - `headless` - `true` for servers without a display.
   - `stt_provider` - `local_whisper` (default) or `third_party_assemblyai` (+ `assembly_ai_api_key`).
   - `post_bridge` - optional TikTok/Instagram cross-post; set `auto_crosspost: true` and fixed `account_ids` for non-interactive use.
3. Never print, commit or paste API keys / SMTP passwords from `config.json`. Ask the user to fill secrets in themselves.
4. Run the preflight and fix every `[FAIL]` before anything else:

```bash
python scripts/preflight_local.py
```

## 2. Commands

```bash
# Ollama models available
python scripts/mpv2_cli.py models

# Accounts (stored in .mp/youtube.json and .mp/twitter.json)
python scripts/mpv2_cli.py accounts list youtube
python scripts/mpv2_cli.py accounts add youtube --nickname "Finance" --niche "personal finance tips" --language English [--firefox-profile PATH]
python scripts/mpv2_cli.py accounts add twitter --nickname "AI news" --topic "AI tools for small businesses"
python scripts/mpv2_cli.py accounts remove youtube --account <uuid>

# YouTube Short: generate only (safe default) - MP4 copied to ./output/
python scripts/mpv2_cli.py youtube generate --account <uuid> [--topic "Why index funds beat stock picking"] [--model llama3.2:3b]

# Upload the exact MP4 that was reviewed (title/description read from the .json next to it)
python scripts/mpv2_cli.py youtube upload --account <uuid> --video output/<file>.mp4 [--title "..."]

# One shot: generate + upload (+ Post Bridge cross-post if auto_crosspost is true)
python scripts/mpv2_cli.py youtube generate --account <uuid> --upload

# Uploaded videos of an account
python scripts/mpv2_cli.py youtube videos --account <uuid>

# Tweet: preview text without opening a browser, then post
python scripts/mpv2_cli.py twitter post --account <uuid> --dry-run
python scripts/mpv2_cli.py twitter post --account <uuid> --text "exact text to post"
```

```bash
# Affiliate marketing (Amazon product -> LLM pitch -> tweet)
python scripts/mpv2_cli.py affiliate add --link "https://www.amazon.com/dp/XXXX?tag=yourtag-20" --account <twitter uuid>
python scripts/mpv2_cli.py affiliate list
python scripts/mpv2_cli.py affiliate pitch --product <product id>     # scrapes + writes pitch, never posts
python scripts/mpv2_cli.py twitter post --account <twitter uuid> --text "<approved pitch>"
```

`affiliate pitch` saves the text to `output/pitch-<id>.txt` and closes Firefox before returning, so
the post step can reuse the same profile. A pitch can exceed X's 280 characters (it ends with the
link): shorten it with the user before posting.

Headless scheduled runs already exist: `python src/cron.py youtube|twitter <uuid> <ollama_model>`
(this is what the in-app CRON scheduler spawns). `bash scripts/upload_video.sh [model]` is the
interactive wrapper for the YouTube one.

## 3. Workflow to follow

1. **Check readiness** - preflight, then `accounts list <provider>`. If no account exists, ask the
   user for nickname, niche/topic, language and the Firefox profile path; don't invent them.
2. **Generate first, publish second.** Run `youtube generate` *without* `--upload`, then show the
   user the title, description, script and the saved MP4 path from `MPV2_RESULT`. For tweets, use
   `--dry-run` and show the text.
3. **Ask before anything public.** Uploading to YouTube, posting to X, cross-posting to
   TikTok/Instagram, and sending outreach email are outward-facing and hard to undo. Get an explicit
   yes for each one, then publish exactly what was reviewed: `youtube upload --video <saved_copy>`
   for the Short, `twitter post --text "<approved text>"` for the tweet. (`generate --upload` and a
   tweet without `--text` produce new content the user hasn't seen - use them only when the user
   explicitly wants unattended publishing.)
   Affiliate pitches follow the same rule: `affiliate pitch` first, then `twitter post --text`.
4. Report the outcome from `MPV2_RESULT` (`uploaded`, `url`, `video_path`, `saved_copy`, `posted`). If a
   step failed, say which one and quote the error.

## 4. Pipeline (for debugging)

`YouTube.generate_video()` in `src/classes/YouTube.py`:
topic (`generate_topic` or `--topic`) → script (`script_sentence_length` sentences) → metadata
(title, description) → image prompts → images via Nano Banana 2 → KittenTTS WAV (`tts_voice`) →
subtitles (Whisper / AssemblyAI) → MoviePy composite with a random song from `Songs/` → `.mp/<uuid>.mp4`.
`upload_video()` then drives YouTube Studio through Selenium/Firefox.

Temporary files live in `.mp/` and **every non-JSON file there is deleted at the start of each run**,
which is why the CLI keeps a copy in `./output/`.

## 5. Troubleshooting

| Symptom | Fix |
|---|---|
| `Ollama is not reachable` / `No Ollama model selected` | Start `ollama serve`, `ollama pull <model>`, set `ollama_model` or pass `--model`. |
| Image generation 400/403 | `nanobanana2_api_key` / `GEMINI_API_KEY` missing or invalid; check `nanobanana2_model`. |
| MoviePy / TextClip error about ImageMagick | Set `imagemagick_path` to a real binary; on Linux check ImageMagick's `policy.xml` allows `@*` paths. |
| `Firefox profile path does not exist` | Point `firefox_profile` (or the account's `firefox_profile`) at the profile dir, e.g. `~/.mozilla/firefox/xxxx.default-release`. |
| Upload stalls on login page | The profile isn't logged in; the user must log in once in normal Firefox with that profile. |
| Selenium can't find a button | YouTube/X UI changed; selectors are in `src/constants.py`. |
| Post Bridge skipped in non-interactive runs | Needs `post_bridge.enabled` and `auto_crosspost: true`; with several accounts per platform also set `account_ids`. |
| `faster-whisper` import error | `pip install faster-whisper`, or switch `stt_provider` to `third_party_assemblyai`. |

## 6. Outreach (interactive only)

Local-business outreach (Google Maps scraper built with Go + SMTP email, `src/classes/Outreach.py`)
is deliberately left out of the CLI: it emails every address it scrapes in one go. It runs only via
`python src/main.py`, option 4. Before running it, confirm with the user that they have the right to
email those businesses and that the message complies with anti-spam law (CAN-SPAM / LGPD / GDPR:
real sender identity, opt-out link), and show them `outreach_message_subject` and the body file.

## 7. Platform rules

Automated posting can break YouTube's and X's terms (spam, repetitive or misleading content,
undisclosed affiliate links). Keep volumes modest, make content accurate, disclose affiliate links,
and set `is_for_kids` correctly. Remind the user once if they ask for high-volume posting.
