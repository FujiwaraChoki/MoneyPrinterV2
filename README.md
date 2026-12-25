![MoneyPrinter: type a topic, get a finished Short](docs/repo/banner.webp)

[![Stars](https://img.shields.io/github/stars/FujiwaraChoki/MoneyPrinterV2?style=flat-square&color=ffc61a&labelColor=141416)](https://github.com/FujiwaraChoki/MoneyPrinterV2)
[![CI](https://img.shields.io/github/actions/workflow/status/FujiwaraChoki/MoneyPrinterV2/ci.yml?branch=main&style=flat-square&label=tests&labelColor=141416)](https://github.com/FujiwaraChoki/MoneyPrinterV2/actions/workflows/ci.yml)
[![Python 3.12](https://img.shields.io/badge/python-3.12-ffc61a?style=flat-square&labelColor=141416)](#requirements)
[![License](https://img.shields.io/github/license/FujiwaraChoki/MoneyPrinterV2?style=flat-square&color=ffc61a&labelColor=141416)](LICENSE)
[![Discord](https://img.shields.io/discord/1134848537704804432?style=flat-square&label=discord&color=ffc61a&labelColor=141416)](https://dsc.gg/fuji-community)

Type a topic, and MoneyPrinter writes the script, finds the pictures, reads it out loud, adds the captions and cuts the video. Use it [in your browser](#in-your-browser), or [run it yourself](#on-your-computer) for free.

## In your browser

**Watch your first Short before you pay for it.** Sign up with your email address, say what your channel is about, choose a language and a tone, and pick a topic. The press starts, and about a minute later your Short plays right on the page.

[![Four questions, then the press prints a banknote that turns into a Short](docs/repo/start.webp)](https://mp.yves.computer)

<a href="https://mp.yves.computer"><img src="docs/repo/go.webp" alt="Print your first Short" height="52"></a>

- **Nothing to install, and no API keys.** Texts, photos and voices are included.
- **60 Shorts a month for $29** plus tax. Cancel anytime.
- **It speaks 14 languages**, and you hear each voice before you choose.
- **The videos are yours.** You download them with 1080 × 1920 pixels, with a title and a description.

<sub>The recording shows the real pages, with shorter waiting times. Photos by Nadin Sh, Peter Fazekas, kwnos Iv, Ekaterina, ArtHouse Studio and Паша Неважно on <a href="https://www.pexels.com">Pexels</a>.</sub>

### Which one is for you?

| | [In your browser](https://mp.yves.computer) | [On your computer](#on-your-computer) |
| --- | --- | --- |
| **Price** | $29 a month plus tax | Free, you only pay for the services you choose |
| **To start** | Sign up with your email address | Install Python 3.12 and choose your services |
| **Texts, pictures and voices** | Included, with photos from Pexels | Your ChatGPT plan, your keys, or models on your computer |
| **Shorts** | 60 a month, up to 5 a day | As many as your computer and services can make |
| **Publishing** | You download the video and upload it yourself | Uploads to YouTube, also on a schedule. TikTok and Instagram work through Post Bridge |
| **Posts for X, affiliate marketing, outreach** | No | Yes |

## On your computer

You need Python 3.12, a service for texts such as your ChatGPT plan, and one for pictures such as Pexels, which is free.

```bash
git clone https://github.com/FujiwaraChoki/MoneyPrinterV2.git
cd MoneyPrinterV2
bash scripts/setup_local.sh
source venv/bin/activate
python src/cli.py dashboard
```

This is for macOS and Linux. On Windows, follow [these steps](#windows-or-by-hand). There is also a [Docker image](docs/Docker.md), and you can [host it for other people](docs/Hosting.md).

## How it works

![Topic, script, pictures, voice, Short](docs/repo/how.webp)

1. Enter a topic, or let MoneyPrinter find one that fits your channel.
2. It writes the script, makes a picture for every scene and reads the text out loud.
3. It cuts the video, with moving pictures, captions that light up word by word, and [your music](docs/YouTube.md) if you add some.
4. You watch it, change the title or the description, and download or publish it. Nothing goes online before that, unless you set up a schedule that publishes.

Language models sometimes invent facts, so check what a Short says before you publish it.

![Three Shorts playing next to each other](docs/repo/shorts.webp)

<sub>MoneyPrinter made the voices, the captions and the videos. The scripts and pictures were made for this demo.</sub>

## The dashboard

![Four Shorts waiting for a review](docs/repo/home.webp)

Everything is in one place: Shorts to review, posts, accounts, schedules and settings. Open a Short to edit and publish it.

![Editing the title and description of a Short](docs/repo/draft.webp)

More about it is in [docs/Dashboard.md](docs/Dashboard.md).

## What else it does on your computer

| | |
| --- | --- |
| **[Posts for X](docs/TwitterBot.md)** | Writes posts about your subject and publishes them |
| **Schedules** | Makes Shorts and posts at fixed times every day, while MoneyPrinter is open |
| **[TikTok and Instagram](docs/PostBridge.md)** | Posts your Shorts there too, through Post Bridge |
| **[Affiliate marketing](docs/AffiliateMarketing.md)** | Reads an Amazon product page, writes a pitch and shares it on X |
| **[Outreach](docs/Outreach.md)** | Finds local businesses and emails them your message, after you confirm it |

## Choose your services

This is for your own computer. [In the browser](https://mp.yves.computer), everything is included. You can mix them as you like, and several cost nothing.

| For | Free | With your account or key |
| --- | --- | --- |
| Texts | [Ollama](https://ollama.com/) on your computer, Groq | [ChatGPT plan](docs/Configuration.md#chatgpt), OpenAI, OpenRouter, your own server |
| Pictures | [Pexels](https://www.pexels.com/api/) photos | [Gemini](https://aistudio.google.com/apikey), OpenAI and compatible servers |
| Voices | KittenTTS (English), Microsoft Edge (many languages) | OpenAI and compatible servers |
| Caption timing | Whisper on your computer | AssemblyAI |

Groq and Pexels need a key, which is free. A ChatGPT plan only covers texts. All settings are explained in [docs/Configuration.md](docs/Configuration.md).

## Installation

### Requirements

- **Python 3.12.** Python 3.13 and newer do not work, because KittenTTS depends on packages that cannot be installed there.
- One service for texts and one for pictures, see [above](#choose-your-services).
- To publish: [Firefox](https://www.mozilla.org/firefox/) with a profile that is logged in to YouTube or X.
- For outreach only: [Go](https://go.dev/dl/).

FFmpeg comes with the Python packages, and ImageMagick is not needed.

### macOS and Linux

`bash scripts/setup_local.sh` creates `venv/` and `config.json`, installs everything and checks your setup.

### Windows, or by hand

```powershell
# Windows (PowerShell)
git clone https://github.com/FujiwaraChoki/MoneyPrinterV2.git
cd MoneyPrinterV2
py -3.12 -m venv venv
.\venv\Scripts\activate
copy config.example.json config.json
python -m pip install -r requirements.txt
python scripts/preflight_local.py
```

```bash
# macOS and Linux
python3.12 -m venv venv
source venv/bin/activate
cp config.example.json config.json
python -m pip install -r requirements.txt
python scripts/preflight_local.py
```

### Your first Short

1. Start the dashboard with `python src/cli.py dashboard`.
2. Press **Continue with ChatGPT**, or choose another service for texts in **Settings**. Choose the one for pictures there too, then press **Check setup**.
3. Add a YouTube account under **Accounts**. It only needs a Firefox profile to publish.
4. Open **New Short** and enter a topic.

## Commands

| Command | What it opens |
| --- | --- |
| `python src/cli.py dashboard` | The [dashboard](docs/Dashboard.md) in your browser |
| `python src/main.py` | The menu in the terminal, with all features |
| `python src/cli.py --help` | Single [commands](docs/CLI.md) for your own scripts |
| `docker compose up -d` | The dashboard in a [container](docs/Docker.md) |
| `python -m hosted serve` | A server where [many people can sign up](docs/Hosting.md) |

## If something does not work

`python scripts/preflight_local.py` tells you what is missing.

<details>
<summary>Errors while installing or starting</summary>

These come from a virtual environment with the wrong Python version or with outdated packages. Delete the `venv` directory and [install](#installation) it again. Do not install single packages in other versions by hand.

- `No matching distribution found for misaki>=0.9.4`, or an import that hangs in `torch`: the environment does not use Python 3.12.
- `No module named ...`, for example `selenium.webdriver.firefox.firefox_binary`, `moviepy.editor` or `jsonschema`
- `cannot import name 'compiler_class' from 'distutils.ccompiler'`

</details>

Otherwise, look through the [issues](https://github.com/FujiwaraChoki/MoneyPrinterV2/issues) or ask on [Discord](https://dsc.gg/fuji-community).

## Contributing

Read [CONTRIBUTING.md](CONTRIBUTING.md) first, and look at the [roadmap](docs/Roadmap.md) for ideas. Everybody follows the [code of conduct](CODE_OF_CONDUCT.md).

If you made your own version of MoneyPrinter, open an issue to have it listed here. The Chinese one is [MoneyPrinterTurbo](https://github.com/harry0703/MoneyPrinterTurbo).

You can support the project by [buying me a coffee](https://www.buymeacoffee.com/fujicodes).

## License

[AGPL-3.0](LICENSE). Thanks to [KittenTTS](https://github.com/KittenML/KittenTTS) and [gpt4free](https://github.com/xtekky/gpt4free).

This project is for educational purposes only. You use it at your own risk, and the author is not liable for losses, damages or misuse. Follow the rules of the platforms you publish on.
