# MoneyPrinter V2

[![Sponsor](https://readme.cash/i/d3t49gsk71.svg)](https://readme.cash/c/d3t49gsk71)


[![madewithlove](https://img.shields.io/badge/made_with-%E2%9D%A4-red?style=for-the-badge&labelColor=orange)](https://github.com/FujiwaraChoki/MoneyPrinterV2)

[![Buy Me A Coffee](https://img.shields.io/badge/Buy%20Me%20A%20Coffee-Donate-brightgreen?logo=buymeacoffee)](https://www.buymeacoffee.com/fujicodes)
[![GitHub license](https://img.shields.io/github/license/FujiwaraChoki/MoneyPrinterV2?style=for-the-badge)](https://github.com/FujiwaraChoki/MoneyPrinterV2/blob/main/LICENSE)
[![GitHub issues](https://img.shields.io/github/issues/FujiwaraChoki/MoneyPrinterV2?style=for-the-badge)](https://github.com/FujiwaraChoki/MoneyPrinterV2/issues)
[![GitHub stars](https://img.shields.io/github/stars/FujiwaraChoki/MoneyPrinterV2?style=for-the-badge)](https://github.com/FujiwaraChoki/MoneyPrinterV2/stargazers)
[![Discord](https://img.shields.io/discord/1134848537704804432?style=for-the-badge)](https://dsc.gg/fuji-community)

An Application that automates the process of making money online.
MPV2 (MoneyPrinter Version 2) is, as the name suggests, the second version of the MoneyPrinter project. It is a complete rewrite of the original project, with a focus on a wider range of features and a more modular architecture.

> **Note:** MPV2 needs Python 3.12. It does not work with Python 3.13 or newer.
> Watch the YouTube video [here](https://youtu.be/wAZ_ZSuIqfk)

## Features

- **YouTube Shorts**: writes a script about your topic or finds one, illustrates it, reads it out in many languages, adds animated captions and music, and uploads the video
- **Dashboard** in the browser: create Shorts, watch and edit them before they go online, manage accounts, schedules and settings
- **Twitter Bot**: writes and publishes posts for X
- **Schedules**: Shorts and posts at fixed times every day
- **Affiliate Marketing** (Amazon + Twitter)
- **Outreach**: finds local businesses and sends them your message
- **Sign in with ChatGPT**: scripts, titles and posts are written with the usage of your ChatGPT plan, without an API key
- **Your choice of services**: ChatGPT, Ollama, OpenAI, OpenRouter, Groq or your own server for texts; Gemini, OpenAI-compatible servers or free Pexels photos for images; KittenTTS, Microsoft Edge or OpenAI-compatible voices
- Cross-posting to TikTok and Instagram with [Post Bridge](docs/PostBridge.md)
- A [hosted version](docs/Hosting.md) where people sign up and make Shorts in the browser, without installing anything: [mp.yves.computer](https://mp.yves.computer)
- A [command line](docs/CLI.md) for your own scripts, and a [Docker image](docs/Docker.md)

![The home page of the dashboard](docs/repo/dashboard-home.png)

![Reviewing a Short in the dashboard](docs/repo/dashboard-draft.png)

## Versions

MoneyPrinter has different versions for multiple languages developed by the community for the community. Here are some known versions:

- Chinese: [MoneyPrinterTurbo](https://github.com/harry0703/MoneyPrinterTurbo)

If you would like to submit your own version/fork of MoneyPrinter, please open an issue describing the changes you made to the fork.

## Requirements

- **Python 3.12.** Other versions are not supported: KittenTTS (the default voice) depends on packages that cannot be installed on Python 3.13 or newer. Check yours with `python --version`.
- A language model: your [ChatGPT plan](docs/Configuration.md#chatgpt), [Ollama](https://ollama.com/) with at least one model (free, on your computer), or an API key for OpenAI, OpenRouter or Groq.
- For the images of YouTube Shorts: a [Gemini API key](https://aistudio.google.com/apikey), an OpenAI key or a free [Pexels key](https://www.pexels.com/api/). A ChatGPT plan does not cover images in other apps.
- To publish: [Firefox](https://www.mozilla.org/firefox/) with a profile that is logged in to YouTube and/or X (Twitter). Selenium downloads the matching geckodriver by itself.
- [Go](https://go.dev/dl/), only if you want to reach out to local businesses per email.

FFmpeg comes with the Python packages, and ImageMagick is not needed. With [Docker](docs/Docker.md), you do not need Python and Firefox for MPV2, only a Firefox to log in once.

## Installation

### macOS and Linux

```bash
git clone https://github.com/FujiwaraChoki/MoneyPrinterV2.git
cd MoneyPrinterV2

# Creates venv/ and config.json, installs everything and checks your setup
bash scripts/setup_local.sh

source venv/bin/activate
```

### Windows, or by hand

```bash
git clone https://github.com/FujiwaraChoki/MoneyPrinterV2.git
cd MoneyPrinterV2

# Create a virtual environment with Python 3.12 and activate it - Windows (PowerShell)
py -3.12 -m venv venv
.\venv\Scripts\activate
copy config.example.json config.json

# Create a virtual environment with Python 3.12 and activate it - macOS and Linux
python3.12 -m venv venv
source venv/bin/activate
cp config.example.json config.json

# Install the requirements
python -m pip install -r requirements.txt

# Check your setup
python scripts/preflight_local.py
```

## Quick start

```bash
# With the virtual environment activated
python src/cli.py dashboard
```

1. Press **Continue with ChatGPT** to write with your ChatGPT plan, or choose another service for texts in **Settings**. Choose the service for images there too, and press **Check setup**.
2. Open **Accounts** and add a YouTube account. It only needs a Firefox profile to publish, not to make drafts.
3. Open **New Short**, enter a topic, and watch the video when it is ready. Nothing goes online before you publish it.

You can also edit `config.json` by hand. All values are explained in [docs/Configuration.md](docs/Configuration.md).

Language models invent facts sometimes, so check what a Short says before you publish it.

## Usage

| Command | Description |
| --- | --- |
| `python src/cli.py dashboard` | The [dashboard](docs/Dashboard.md) in your browser |
| `python src/main.py` | The menu in the terminal, with all features |
| `python src/cli.py --help` | Single [commands](docs/CLI.md) without questions |
| `docker compose up -d` | The dashboard in a [container](docs/Docker.md) |
| `python -m hosted serve` | A server on the internet where [many people can sign up](docs/Hosting.md) |

## Troubleshooting

The errors below come from a virtual environment with the wrong Python version or with outdated packages. Delete the `venv` directory and follow the [installation](#installation) again. Do not install single packages in other versions by hand.

- `No matching distribution found for misaki>=0.9.4`, or an import that hangs in `torch`: the environment does not use Python 3.12.
- `No module named ...`, for example `selenium.webdriver.firefox.firefox_binary`, `moviepy.editor` or `jsonschema`
- `cannot import name 'compiler_class' from 'distutils.ccompiler'`

For everything else, `python scripts/preflight_local.py` tells you what is missing.

## Documentation

- [Configuration](docs/Configuration.md)
- [Dashboard](docs/Dashboard.md)
- [Command line](docs/CLI.md)
- [Docker](docs/Docker.md)
- [Hosting](docs/Hosting.md)
- [YouTube Shorts](docs/YouTube.md)
- [Twitter Bot](docs/TwitterBot.md)
- [Affiliate Marketing](docs/AffiliateMarketing.md)
- [Outreach](docs/Outreach.md)
- [Post Bridge](docs/PostBridge.md)
- [Roadmap](docs/Roadmap.md)

## Scripts

The `scripts` directory contains some helpers:

- `bash scripts/setup_local.sh`: Sets up the project on macOS and Linux. It only fills in empty values of an existing `config.json`.
- `python scripts/preflight_local.py`: Checks your Python version, packages, configuration and the services you selected.
- `bash scripts/upload_video.sh`: Generates and uploads a YouTube Short for one of your accounts, without going through the menu.

## Contributing

Please read [CONTRIBUTING.md](CONTRIBUTING.md) for the process of submitting pull requests to us. Check out [docs/Roadmap.md](docs/Roadmap.md) for a list of planned features.

## Code of Conduct

Please read [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) for details on our code of conduct.

## License

MoneyPrinterV2 is licensed under `Affero General Public License v3.0`. See [LICENSE](LICENSE) for more information.

## Acknowledgments

- [KittenTTS](https://github.com/KittenML/KittenTTS)
- [gpt4free](https://github.com/xtekky/gpt4free)

## Disclaimer

This project is for educational purposes only. The author will not be responsible for any misuse of the information provided. All the information on this website is published in good faith and for general information purposes only. The author does not make any warranties about the completeness, reliability, and accuracy of this information. Any action you take upon the information you find on this website (FujiwaraChoki/MoneyPrinterV2) is strictly at your own risk. The author will not be liable for any losses and/or damages in connection with the use of our website.
