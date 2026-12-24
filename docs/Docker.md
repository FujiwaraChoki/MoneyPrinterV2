# Docker

The image contains the [dashboard](./Dashboard.md), Firefox ESR and everything that creates Shorts. You need Docker with Compose. The image is about 3.6 GB.

## Start

```bash
git clone https://github.com/FujiwaraChoki/MoneyPrinterV2.git
cd MoneyPrinterV2

# Everything that is kept is in these folders
mkdir -p docker-data/config docker-data/mp docker-data/output docker-data/profiles docker-data/songs
cp config.example.json docker-data/config/config.json
```

Edit `docker-data/config/config.json`:

- `dashboard_password`: at least 12 characters. The container does not start without it, because the dashboard listens on the network of the container.
- The settings for texts and images, see [Configuration.md](./Configuration.md). You can also change them in the dashboard later.

```bash
docker compose up -d --build
```

Open <http://127.0.0.1:8765>. If it does not answer, `docker compose logs` shows the reason.

| Folder in `docker-data/` | Content |
| --- | --- |
| `config` | `config.json` |
| `mp` | Accounts, schedules, the ChatGPT login and temporary files |
| `output` | The drafts with their videos |
| `profiles` | Firefox profiles |
| `songs` | Your background music |

The speech models are downloaded when they are first used, into the volume `models`.

## Settings of the container

Put these into a file called `.env` next to `compose.yaml` if you need them:

| Variable | Default | Description |
| --- | --- | --- |
| `MPV2_PORT` | `8765` | The port on your computer. |
| `MPV2_UID`, `MPV2_GID` | `1000` | On Linux, the user who owns `docker-data`. `id -u` and `id -g` show yours. |
| `TZ` | `UTC` | The time zone of schedules, e.g. `Europe/Zurich`. |

The dashboard is only reachable from your own computer. If you change `127.0.0.1` in `compose.yaml`, read [Other devices](./Dashboard.md#other-devices) first.

## ChatGPT

You can [sign in with ChatGPT](./Configuration.md#chatgpt) in the dashboard. The last page of the sign-in cannot reach the container, so your browser says that it cannot be loaded. Copy the address of that page, open **The last page does not load?** in the dashboard, and paste it there.

In a terminal, `docker compose exec mpv2 python src/cli.py chatgpt login --no-browser` does the same.

## Ollama

Inside the container, `127.0.0.1` is the container itself. For an Ollama on the same computer, set:

```json
"ollama_base_url": "http://host.docker.internal:11434"
```

On Linux, Ollama only accepts connections from the computer itself by default. Let it listen on other addresses too by setting [`OLLAMA_HOST`](https://docs.ollama.com/faq) to `0.0.0.0` for the Ollama service, and make sure that your firewall lets the container in but nobody else. Ollama has no password.

## Firefox profiles

You only need a profile to publish, drafts work without one. The container has no window in which you could log in, so it uses a copy of a profile from your computer:

1. Create a [profile](./Configuration.md#firefox-profile) for MPV2, log in to YouTube or X, and close Firefox.
2. Copy its "Root Directory" to `docker-data/profiles/mpv2`.
3. Set `firefox_profile` to `/profiles/mpv2` in `config.json`. The dashboard then offers it when you add an account.

For more profiles, add the account in a terminal:

```bash
docker compose exec mpv2 python src/cli.py accounts add --platform youtube --nickname "Second" --niche "history" --firefox-profile /profiles/second
```

A profile contains your logins, and `mp` the one for ChatGPT. Treat `docker-data` like a password. If a website logs you out, log in again on your computer and copy the profile again.

## Good to know

- All commands of the [command line](./CLI.md) work with `docker compose exec mpv2 python src/cli.py ...`.
- [Outreach](./Outreach.md) does not work in the container, because it needs Go.
- Speech recognition uses the processor. The image has no support for graphics cards.
- Update with `git pull`, then `docker compose up -d --build`.
- `docker compose down` stops everything and keeps your data.
