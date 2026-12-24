# YouTube Shorts Automater

MPV2 uses a similar implementation of V1 (see [MPV1](https://github.com/FujiwaraChoki/MoneyPrinter)), to generate Video-Files and upload them to YouTube Shorts.

In contrast to V1, V2 uses AI generated images as the visuals for the video, instead of using stock footage. This makes the videos more unique and less likely to be flagged by YouTube. V2 also supports music right from the get-go.

## Relevant Configuration

In your `config.json`, you need the following attributes filled out, so that the bot can function correctly.

```json
{
  "headless": true,
  "ollama_base_url": "http://127.0.0.1:11434",
  "ollama_model": "llama3.2:3b",
  "nanobanana2_api_key": "Your Gemini API key",
  "nanobanana2_model": "gemini-3.1-flash-image-preview",
  "tts_voice": "Jasper",
  "stt_provider": "local_whisper",
  "whisper_model": "base",
  "font": "bold_font.ttf",
  "script_sentence_length": 4,
  "zip_url": "",
  "threads": 4,
  "is_for_kids": false
}
```

All values are explained in [Configuration.md](./Configuration.md).

The voiceover only speaks English, whatever language an account has.

When you create a YouTube account in MPV2, you are asked for the [Firefox profile](./Configuration.md#firefox-profile) that is logged in to YouTube. If the Google account has several channels, also enter the ID of the channel to upload to (it starts with `UC`).

Firefox is only needed to upload. Every generated video is also kept in the `output/` directory, so you can use it without uploading it. Uploaded videos are unlisted.

Background music is optional: put audio files into the `Songs/` directory, or set `zip_url` to a ZIP file that contains some.

## Custom Topics

By default, MPV2 asks the LLM to come up with a video idea based on the account's niche. If you already know what the Short should be about, pick **Upload Short with custom topic** from the YouTube menu instead of **Upload Short**.

You will be prompted for the topic / video idea, e.g. `Why index funds beat stock picking`. The topic generation step is skipped and your text is used as the subject for the script, title, description and image prompts. Everything else (script, metadata, images, voiceover, subtitles, upload, Post Bridge cross-post) works exactly the same.

Leaving the topic empty returns you to the menu without generating anything.

## Scheduled uploads

**Setup CRON Job** generates and uploads a Short once, twice (10:00 and 16:00) or three times (08:00, 12:00 and 18:00) a day. The jobs only run while MPV2 is open, and are gone once you quit it. If you quit with **Quit** while a job is running, MPV2 waits for it to finish. Ctrl+C at a menu question stops it.
