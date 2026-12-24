# Twitter Bot

This bot is designed to automate the process of growing a Twitter account. Once you created a new account in MPV2, provide the path to the [Firefox profile](./Configuration.md#firefox-profile) that is logged in to X (Twitter), and the bot will post tweets about the topic you provided during the account creation.

## Relevant Configuration

In your `config.json`, you need the following attributes filled out, so that the bot can function correctly.

```json
{
  "twitter_language": "Any Language, formatting doesn't matter",
  "headless": true,
  "ollama_base_url": "http://127.0.0.1:11434",
  "ollama_model": "llama3.2:3b"
}
```

## Scheduled posts

**Setup CRON Job** posts once, twice (10:00 and 16:00) or three times (08:00, 12:00 and 18:00) a day. The jobs only run while MPV2 is open, and are gone once you quit it. If you quit with **Quit** while a job is running, MPV2 waits for it to finish. Ctrl+C at a menu question stops it.
