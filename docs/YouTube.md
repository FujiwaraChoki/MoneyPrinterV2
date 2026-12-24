# YouTube Shorts Automater

MPV2 writes a script about a topic, illustrates it, reads it out, adds captions and music, and uploads the finished Short to YouTube.

## Setup

1. Choose a language model and an image service, see [Configuration.md](./Configuration.md). With a [ChatGPT plan](./Configuration.md#chatgpt), you need no API key for the language model, but still a service for the images.
2. Create a YouTube account in MPV2, in the dashboard, the menu or with `python src/cli.py accounts add`:

| Field | Description |
| --- | --- |
| Nickname | The name of the account in MPV2. |
| Firefox profile | The [profile](./Configuration.md#firefox-profile) that is logged in to YouTube. Only needed to publish: without one, you can create drafts and schedules that keep the Shorts as drafts. |
| Niche | What the channel is about, e.g. `space facts`. |
| Language | The language of the script, voice, title and description. |
| Channel ID | Only if the Google account has several channels: the ID of the one to upload to. It starts with `UC`. |
| Voice and style | Optional, e.g. `dry humour, talks to beginners`. It shapes the topics, scripts, titles and descriptions. |

For other languages than English, set `tts_provider` to `auto` or `edge`. The default voice only speaks English.

## How a Short is made

1. **Topic**: the language model finds one that fits the niche and is not about the same as the last 30 titles and topics of the account. If you enter a topic, it is used as it is.
2. **Script**: the script, a matching description for every image, the title, the description and the tags.
3. **Images**: up to 10, depending on the length of the script. If an image fails, the one next to it is shown longer.
4. **Voice**: the script is read out.
5. **Captions**: MPV2 finds out when each word is spoken.
6. **Render**: slow camera movements, crossfades, captions with the spoken word highlighted, and music that gets quieter under the voice. The result is a 1080x1920 MP4 file with 30 frames per second.

Language models make mistakes and invent facts. Watch every Short and check its claims before you publish it.

## Drafts

Every video is saved as a draft in `output/`, in its own folder with `video.mp4`, `thumbnail.jpg` and `draft.json`. You can watch and edit it, publish it later, or use the video without uploading it. The folder stays after publishing until you delete the draft.

If publishing was interrupted, or Firefox stopped answering after the last click, MPV2 cannot know whether the video is online. The draft is then marked as `failed`, and the first attempt to publish it after a crash is refused with this warning. Look into YouTube Studio before you publish the draft again.

Uploaded videos are unlisted, unless you choose something else or change `youtube_visibility`. After the upload, MPV2 can also post the Short on TikTok and Instagram, see [PostBridge.md](./PostBridge.md).

## Music

Put audio files into `Songs/`, or set `zip_url` to a ZIP file that contains some. It is downloaded before the next Short, if `Songs/` is empty. MPV2 picks a random song for each video. Only use music that you are allowed to publish.

## Schedules

A schedule creates a Short every day at the times you choose, and publishes it or keeps it as a draft. You can set it up in the dashboard, with **Setup CRON Job** in the menu, or with `python src/cli.py schedule add`.

Schedules are saved, but they only run while MPV2 is open: the menu, the dashboard or `python src/cli.py schedule run`. Times that were missed while it was closed are skipped, except for the last five minutes.
