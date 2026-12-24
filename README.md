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

- [x] Twitter Bot (with CRON Jobs => `scheduler`)
- [x] YouTube Shorts Automator (with CRON Jobs => `scheduler`)
- [x] Affiliate Marketing (Amazon + Twitter)
- [x] Find local businesses & cold outreach

## Versions

MoneyPrinter has different versions for multiple languages developed by the community for the community. Here are some known versions:

- Chinese: [MoneyPrinterTurbo](https://github.com/harry0703/MoneyPrinterTurbo)

If you would like to submit your own version/fork of MoneyPrinter, please open an issue describing the changes you made to the fork.

## Requirements

- **Python 3.12.** Other versions are not supported: KittenTTS (the voiceover) depends on packages that cannot be installed on Python 3.13 or newer. Check yours with `python --version`.
- [Ollama](https://ollama.com/) with at least one model, e.g. `ollama pull llama3.2:3b`. It writes all texts.
- [Firefox](https://www.mozilla.org/firefox/) with a profile that is logged in to YouTube and/or X (Twitter). Selenium downloads the matching geckodriver by itself.
- A [Gemini API key](https://aistudio.google.com/apikey) to generate the images of YouTube Shorts.
- [Go](https://go.dev/dl/), only if you want to reach out to local businesses per email.

FFmpeg comes with the Python packages, and ImageMagick is no longer needed.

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

Then fill out the values in `config.json`. All of them are explained in [docs/Configuration.md](docs/Configuration.md).

## Usage

```bash
# Run the application, with the virtual environment activated
python src/main.py
```

## Troubleshooting

The errors below come from a virtual environment with the wrong Python version or with outdated packages. Delete the `venv` directory and follow the [installation](#installation) again. Do not install single packages in other versions by hand.

- `No matching distribution found for misaki>=0.9.4`, or an import that hangs in `torch`: the environment does not use Python 3.12.
- `No module named 'selenium.webdriver.firefox.firefox_binary'`, `No module named 'moviepy.video.fx.crop'` or `No module named 'moviepy.editor'`
- `cannot import name 'compiler_class' from 'distutils.ccompiler'`

For everything else, `python scripts/preflight_local.py` tells you what is missing.

## Documentation

- [Configuration](docs/Configuration.md)
- [YouTube Shorts](docs/YouTube.md)
- [Twitter Bot](docs/TwitterBot.md)
- [Affiliate Marketing](docs/AffiliateMarketing.md)
- [Outreach](docs/Outreach.md)
- [Post Bridge](docs/PostBridge.md)
- [Roadmap](docs/Roadmap.md)

## Scripts

The `scripts` directory contains some helpers:

- `bash scripts/setup_local.sh`: Sets up the project on macOS and Linux. It only fills in empty values of an existing `config.json`.
- `python scripts/preflight_local.py`: Checks your Python version, packages, configuration and Ollama.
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
