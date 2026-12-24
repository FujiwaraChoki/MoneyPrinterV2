# Twitter Bot

The bot writes posts about the topic of an account and publishes them on X (Twitter) with Firefox.

## Setup

Choose a language model, for example your [ChatGPT plan](./Configuration.md#chatgpt), and set `twitter_language` to the language of your posts. Then create a Twitter account in MPV2, in the dashboard, the menu or with `python src/cli.py accounts add`:

| Field | Description |
| --- | --- |
| Nickname | The name of the account in MPV2. |
| Firefox profile | The [profile](./Configuration.md#firefox-profile) that is logged in to X. |
| Topic | What the account posts about. |
| Voice and style | Optional, e.g. `short sentences, no jokes`. |

## Posting

In the dashboard and with `python src/cli.py tweet create`, you see the text before it is posted. **Post something** in the menu writes and publishes a post right away.

The bot knows the latest posts of the account and avoids repeating them. Posts have at most 280 characters, counted like X does.

## Schedules

A schedule posts every day at the times you choose, without asking. You can set it up in the dashboard, with **Setup CRON Job** in the menu, or with `python src/cli.py schedule add`. Schedules are saved, but they only run while MPV2 is open: the menu, the dashboard or `python src/cli.py schedule run`.
