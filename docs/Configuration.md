# Configuration

All settings are in `config.json` in the root directory. It is a copy of [`config.example.json`](../config.example.json). You can edit it by hand, or change the settings on the Settings page of the [dashboard](./Dashboard.md).

Every key is optional. Missing keys use the default from the tables below, so an older `config.json` keeps working.

`config.json` is a JSON file, so backslashes in Windows paths must be doubled: `C:\\Users\\you\\...`.

`python scripts/preflight_local.py` checks your settings, including the API keys of the services you selected. For Pexels, that uses one search request.

## Writing: the language model

`llm_provider` selects the service that writes topics, scripts, titles and posts.

| `llm_provider` | Needs | Model |
| --- | --- | --- |
| `ollama` (default) | [Ollama](https://ollama.com/) at `ollama_base_url` (default `http://127.0.0.1:11434`) | `ollama_model`. If it is empty and only one model is installed, that one is used. With several, `python src/main.py` lets you pick one, and everything else needs this value. |
| `chatgpt` | Your ChatGPT account, see [below](#chatgpt). No API key. | `chatgpt_model`. If it is empty, the one that ChatGPT recommends is used. |
| `openai` | `openai_api_key` | `openai_model` (default `gpt-6-luna`) |
| `openrouter` | `openrouter_api_key` | `openrouter_model` (default `openai/gpt-6-luna`) |
| `groq` | `groq_api_key` | `groq_model` (default `openai/gpt-oss-120b`) |
| `custom` | `custom_llm_base_url`: any server with an OpenAI-compatible API. This is the URL that ends before `/chat/completions`, e.g. `http://127.0.0.1:1234/v1`. `custom_llm_api_key` only if the server wants one. | `custom_llm_model` (required) |

Models that think before they answer wrote better scripts with fewer mistakes in our tests. No model is always right, so watch a Short before you publish it.

If a reply of an Ollama model does not fit into the context that Ollama chose, MPV2 asks again with a context of 16384 tokens.

### ChatGPT

Topics, scripts, titles and posts can be written with the usage that your ChatGPT plan includes. Press **Continue with ChatGPT** in the [dashboard](./Dashboard.md), or run `python src/cli.py chatgpt login`. You sign in on the website of OpenAI and allow MPV2 to use your plan. After that, `llm_provider` is set to `chatgpt`.

- **It only covers texts.** OpenAI does not offer images, voices and speech recognition this way, so Shorts still need another service for [images](#images).
- It counts towards the limits of your plan. [Manage usage](https://chatgpt.com/settings/usage) shows them, and you can set a limit for MPV2 there. When it is reached, MPV2 stops with a message and does not switch to a service that costs money.
- OpenAI decides which accounts and plans may do this. If yours may not, MPV2 tells you, and you need another service.
- The login is stored in `.mp/chatgpt.json`, which only your user can read on macOS and Linux. Treat this file like a password. MPV2 never sees your ChatGPT password, and the dashboard never sends the login to the browser.
- If the browser runs on another computer than MPV2, or MPV2 runs in a container, the last page of the sign-in cannot be loaded. Copy its address (`http://127.0.0.1:.../auth/callback?...`) and paste it into the dashboard or the terminal.
- `python src/cli.py chatgpt logout` or **Sign out** ends the session.

This uses OpenAI's [ChatGPT plan usage for open source apps](https://developers.openai.com/siwc/token-sharing-open-source).

### Scripts and posts

| Key | Default | Description |
| --- | --- | --- |
| `script_sentence_length` | `4` | The number of sentences in a script. Four are about 20 to 25 seconds. The model may write one more or less. |
| `twitter_language` | `English` | The language of posts for X. |

## Images

`image_provider` selects where the images of a Short come from.

| `image_provider` | Needs |
| --- | --- |
| `gemini` (default) | `nanobanana2_api_key`: a [Gemini API key](https://aistudio.google.com/apikey) |
| `openai` | `openai_image_api_key`. Works with OpenAI and other servers with the same API. |
| `pexels` | `pexels_api_key`: free stock photos instead of generated images. Get a key at [pexels.com/api](https://www.pexels.com/api/). The photographers are credited in the description of the video. |

| Key | Default | Description |
| --- | --- | --- |
| `nanobanana2_model` | `gemini-3.1-flash-image` | The Gemini image model. The old name `gemini-3.1-flash-image-preview` no longer exists at Google and is replaced automatically. |
| `nanobanana2_aspect_ratio` | `9:16` | The aspect ratio of Gemini images. |
| `nanobanana2_api_base_url` | `https://generativelanguage.googleapis.com/v1beta` | The address of the Gemini API. |
| `openai_image_base_url` | `https://api.openai.com/v1` | The URL that ends before `/images/generations`. |
| `openai_image_model` | `gpt-image-2.6-flare` | The image model. |
| `openai_image_size` | `1008x1792` | Width and height. OpenAI needs multiples of 16. |

## Voice

`tts_provider` selects who reads the script.

| `tts_provider` | Description |
| --- | --- |
| `kitten` (default) | [KittenTTS](https://github.com/KittenML/KittenTTS), on your computer. **It only speaks English.** `tts_voice` is `Bella`, `Jasper` (default), `Luna`, `Bruno`, `Rosie`, `Hugo`, `Kiki` or `Leo`. |
| `edge` | The online voices of Microsoft Edge. Free, no key, many languages. It also reports when each word is spoken, so the captions need no speech recognition. |
| `openai` | Any server with an OpenAI-compatible `/audio/speech` API. |
| `auto` | `kitten` for English accounts, `edge` for all other languages. |

| Key | Default | Description |
| --- | --- | --- |
| `edge_tts_voice` | empty | Empty chooses a voice for the language of the account. `edge-tts --list-voices` lists all of them. A voice of another language is ignored, unless it is a multilingual one. |
| `openai_tts_base_url` | `https://api.openai.com/v1` | The URL that ends before `/audio/speech`. |
| `openai_tts_api_key` | empty | The API key, if the server needs one. |
| `openai_tts_model` | empty | The speech model, required for `openai`. |
| `openai_tts_voice` | `alloy` | The voice. |

## Captions and video

| Key | Default | Description |
| --- | --- | --- |
| `caption_style` | `bold` | `bold`: large capitals, the spoken word is yellow. `clean`: smaller, more words at once, the spoken word is light blue. `karaoke`: a purple box follows the voice. `none`: no captions. |
| `font` | `bold_font.ttf` | A file in `fonts/`, or an absolute path. The bundled font only has capitals and almost no accented letters. If it lacks a letter, a font of your system is used for the captions. |
| `stt_provider` | `local_whisper` | Finds out when each word is spoken, if the voice does not tell. `local_whisper` runs on your computer, `third_party_assemblyai` needs `assembly_ai_api_key`. The captions always show the words of the script. |
| `whisper_model` | `base` | For example `tiny`, `base`, `small`, `medium` or `large-v3`. |
| `whisper_device` | `auto` | `auto`, `cpu` or `cuda`. If the graphics card cannot be used, the processor does the work. |
| `whisper_compute_type` | `int8` | For example `int8`, `float16` or `float32`. |
| `assembly_ai_api_key` | empty | Your [AssemblyAI](https://www.assemblyai.com/app/) key. |
| `threads` | `2` | The number of threads that encode the video. |
| `zip_url` | empty | The URL of a ZIP file with songs for the background. It is downloaded before the next Short is made, if `Songs/` is empty. You can also put audio files into `Songs/` yourself. Without songs, videos have no music. |

## Publishing

| Key | Default | Description |
| --- | --- | --- |
| `youtube_visibility` | `unlisted` | `unlisted`, `private` or `public`. Used by schedules and whenever you do not choose another one. |
| `is_for_kids` | `false` | Whether Shorts are marked as made for kids. |
| `firefox_profile` | empty | The profile that is offered when you create an account. Only publishing needs one, YouTube drafts work without it. See [Firefox profile](#firefox-profile). |
| `headless` | `false` | If `true`, the Firefox window is hidden while MPV2 publishes. |

`post_bridge` is an object, see [PostBridge.md](./PostBridge.md):

| Key | Default | Description |
| --- | --- | --- |
| `enabled` | `false` | Also publish Shorts on TikTok and Instagram after the YouTube upload. |
| `api_key` | empty | Your Post Bridge API key. |
| `platforms` | `["tiktok", "instagram"]` | The platforms to post to. |
| `account_ids` | `[]` | Fixed Post Bridge account IDs, so that nobody has to choose. |
| `auto_crosspost` | `false` | Post without asking. The menu asks otherwise. The dashboard, the command line and schedules skip Post Bridge if this is `false`. |

## Outreach

See [Outreach.md](./Outreach.md).

| Key | Default | Description |
| --- | --- | --- |
| `google_maps_scraper_niche` | empty | What to search for on Google Maps, e.g. `hotels in zurich`. |
| `scraper_timeout` | `300` | How many seconds the scraper runs. It does not stop by itself, so this must be greater than `0`. |
| `outreach_message_subject` | `I have a question...` | The subject. `{{COMPANY_NAME}}` is replaced. |
| `outreach_message_body_file` | `outreach_message.html` | The HTML file with your message, relative to the root directory. You have to create it. |
| `outreach_max_emails` | `50` | The most emails one run sends. The next run goes on with the rest. |
| `outreach_email_pause` | `10` | Seconds between two emails, from `0` to `3600`. |
| `google_maps_scraper` | release 0.9.7 | The source code (ZIP) of the [Google Maps scraper](https://github.com/gosom/google-maps-scraper). It is recommended to keep the default. |
| `email` | | An object with `smtp_server` (default `smtp.gmail.com`), `smtp_port` (default `587`), `username` (your full address, also the sender) and `password`. Gmail needs an [app password](https://support.google.com/accounts/answer/185833). Port `465` uses TLS from the start, all others STARTTLS. |

## Application

| Key | Default | Description |
| --- | --- | --- |
| `verbose` | `true` | Print more information. |
| `dashboard_password` | empty | If it is set, the [dashboard](./Dashboard.md) asks for it. It needs at least 12 characters before other devices may connect. |

## Environment variables

A key can also come from the environment. It is used when the value in `config.json` is empty.

| Variable | Used for |
| --- | --- |
| `OPENAI_API_KEY` | `openai_api_key` |
| `OPENROUTER_API_KEY` | `openrouter_api_key` |
| `GROQ_API_KEY` | `groq_api_key` |
| `GEMINI_API_KEY` | `nanobanana2_api_key` |
| `PEXELS_API_KEY` | `pexels_api_key` |
| `POST_BRIDGE_API_KEY` | `post_bridge.api_key` |

If `openai_image_api_key` or `openai_tts_api_key` is empty, the general OpenAI key is used, but only for `https://api.openai.com/v1`. It is never sent to another server.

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
