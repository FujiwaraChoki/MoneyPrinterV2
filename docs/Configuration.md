# Configuration

All your configurations will be in a file in the root directory, called `config.json`, which is a copy of `config.example.json`. You can change the values in `config.json` to your liking. Missing values fall back to the defaults shown in the [example](#example).

`config.json` is a JSON file, so backslashes in Windows paths must be doubled: `C:\\Users\\you\\...`.

## Values

- `verbose`: `boolean` - If `true`, the application will print out more information.
- `firefox_profile`: `string` - The path to the Firefox profile that is offered as default when you create an account in MPV2. See [Firefox profile](#firefox-profile).
- `headless`: `boolean` - If `true`, the application will run in headless mode. This means that the browser will not be visible.
- `ollama_base_url`: `string` - Base URL of your local Ollama server (default: `http://127.0.0.1:11434`).
- `ollama_model`: `string` - Ollama model to use for text generation (e.g. `llama3.2:3b`). If empty, the app queries Ollama at startup and lets you pick from the available models interactively. `scripts/upload_video.sh` needs this value, unless you pass it a model.
- `twitter_language`: `string` - The language that will be used to generate & post tweets.
- `nanobanana2_api_base_url`: `string` - Nano Banana 2 API base URL (default: `https://generativelanguage.googleapis.com/v1beta`).
- `nanobanana2_api_key`: `string` - API key for Nano Banana 2 (Gemini image API). If empty, MPV2 falls back to environment variable `GEMINI_API_KEY`.
- `nanobanana2_model`: `string` - Nano Banana 2 model name (default: `gemini-3.1-flash-image-preview`).
- `nanobanana2_aspect_ratio`: `string` - Aspect ratio for generated images (default: `9:16`).
- `threads`: `number` - The amount of threads that MoviePy uses to write the video (default: `2`).
- `is_for_kids`: `boolean` - If `true`, the application will upload the video to YouTube Shorts as a video for kids.
- `google_maps_scraper`: `string` - The URL to the source code (ZIP) of the [Google Maps scraper](https://github.com/gosom/google-maps-scraper) that [Outreach](./Outreach.md) uses. It is recommended to use the default value.
- `zip_url`: `string` - The URL to a ZIP file with songs for the background music of YouTube Shorts. Optional: you can also put audio files into the `Songs/` directory yourself. Without any songs, videos have no music.
- `email`: `object`:
    - `smtp_server`: `string` - Your SMTP server (default: `smtp.gmail.com`).
    - `smtp_port`: `number` - The port of your SMTP server (default: `587`). Port `465` uses TLS from the start, all other ports use STARTTLS. Unencrypted connections are not supported.
    - `username`: `string` - Your full email address. It is used to log in and as the sender.
    - `password`: `string` - Your email password. Gmail needs an [app password](https://support.google.com/accounts/answer/185833) instead of the password of your account.
- `google_maps_scraper_niche`: `string` - What to search for on Google Maps, e.g. `hotels in zurich`.
- `scraper_timeout`: `number` - How many seconds the Google Maps scraper runs (default: `300`). Businesses found by then are used. Must be greater than `0`: the scraper does not stop by itself, so there is no unlimited time.
- `outreach_message_subject`: `string` - The subject of your outreach message. `{{COMPANY_NAME}}` will be replaced with the company name.
- `outreach_message_body_file`: `string` - The file that contains the body of your outreach message, should be HTML. The path is relative to the root directory of the project. You have to create this file yourself, see [Outreach](./Outreach.md). `{{COMPANY_NAME}}` will be replaced with the company name.
- `stt_provider`: `string` - Provider for subtitle transcription. Default is `local_whisper`. Options:
    * `local_whisper`
    * `third_party_assemblyai`
- `whisper_model`: `string` - Whisper model for local transcription (for example `base`, `small`, `medium`, `large-v3`).
- `whisper_device`: `string` - Device for local Whisper (`auto`, `cpu`, `cuda`).
- `whisper_compute_type`: `string` - Compute type for local Whisper (`int8`, `float16`, etc.).
- `assembly_ai_api_key`: `string` - Your Assembly AI API key, only needed for `third_party_assemblyai`. Get yours from [here](https://www.assemblyai.com/app/).
- `tts_voice`: `string` - Voice for KittenTTS text-to-speech. Default is `Jasper`. Options: `Bella`, `Jasper`, `Luna`, `Bruno`, `Rosie`, `Hugo`, `Kiki`, `Leo`. KittenTTS only speaks English, texts in other languages are not pronounced correctly.
- `font`: `string` - The font of the subtitles: the name of a `.ttf` file in the `fonts/` directory, or an absolute path. The default font has almost no accented letters and no other scripts. If a letter is missing, MPV2 uses a font of your system that has it.
- `script_sentence_length`: `number` - The number of sentences in the generated video script (default: `4`).
- `post_bridge`: `object`:
    - `enabled`: `boolean` - Enables Post Bridge cross-posting after successful YouTube uploads.
    - `api_key`: `string` - Your Post Bridge API key. If empty, MPV2 falls back to `POST_BRIDGE_API_KEY`.
    - `platforms`: `string[]` - Platforms to target. Supported values in v1 are `tiktok` and `instagram`.
    - `account_ids`: `number[]` - Optional fixed Post Bridge account IDs to avoid account-selection prompts.
    - `auto_crosspost`: `boolean` - If `true`, cross-post automatically after a successful YouTube upload. If `false`, interactive runs ask and cron runs skip.

## Firefox profile

MPV2 never logs in for you. It uses a Firefox profile in which you are already logged in to YouTube and/or X (Twitter).

1. Open `about:profiles` in Firefox. It is recommended to create a separate profile for MPV2.
2. Launch the profile and log in to your accounts.
3. Copy the "Root Directory" of the profile, and use it as `firefox_profile` or enter it when you create an account in MPV2.
4. Close all windows of that profile before MPV2 uses it.

`scripts/setup_local.sh` fills in the default profile if `firefox_profile` is empty. Profiles are usually in one of these directories:

| System | Directory |
| --- | --- |
| Windows | `%APPDATA%\Mozilla\Firefox\Profiles` |
| macOS | `~/Library/Application Support/Firefox/Profiles` |
| Linux | `~/.mozilla/firefox` or `~/.config/mozilla/firefox` |
| Linux (Snap) | `~/snap/firefox/common/.mozilla/firefox` |
| Linux (Flatpak) | `~/.var/app/org.mozilla.firefox/.mozilla/firefox` |

MPV2 cannot control a Firefox installed with Flatpak. If you use one, also install the regular Firefox.

## Example

```json
{
  "verbose": true,
  "firefox_profile": "",
  "headless": false,
  "ollama_base_url": "http://127.0.0.1:11434",
  "ollama_model": "",
  "twitter_language": "English",
  "nanobanana2_api_base_url": "https://generativelanguage.googleapis.com/v1beta",
  "nanobanana2_api_key": "",
  "nanobanana2_model": "gemini-3.1-flash-image-preview",
  "nanobanana2_aspect_ratio": "9:16",
  "threads": 2,
  "zip_url": "",
  "is_for_kids": false,
  "google_maps_scraper": "https://github.com/gosom/google-maps-scraper/archive/refs/tags/v0.9.7.zip",
  "email": {
    "smtp_server": "smtp.gmail.com",
    "smtp_port": 587,
    "username": "",
    "password": ""
  },
  "google_maps_scraper_niche": "",
  "scraper_timeout": 300,
  "outreach_message_subject": "I have a question...",
  "outreach_message_body_file": "outreach_message.html",
  "stt_provider": "local_whisper",
  "whisper_model": "base",
  "whisper_device": "auto",
  "whisper_compute_type": "int8",
  "assembly_ai_api_key": "",
  "tts_voice": "Jasper",
  "font": "bold_font.ttf",
  "script_sentence_length": 4,
  "post_bridge": {
    "enabled": false,
    "api_key": "",
    "platforms": ["tiktok", "instagram"],
    "account_ids": [],
    "auto_crosspost": false
  }
}
```

## Environment Variable Fallbacks

- `GEMINI_API_KEY`: used when `nanobanana2_api_key` is empty.
- `POST_BRIDGE_API_KEY`: used when `post_bridge.api_key` is empty.

Example:

```bash
export GEMINI_API_KEY="your_api_key_here"
export POST_BRIDGE_API_KEY="your_post_bridge_api_key_here"
```

See [PostBridge.md](./PostBridge.md) for the full Post Bridge setup and behavior details.
