# Dashboard

The dashboard is a web page on your own computer. You create Shorts there, watch and edit them, publish them, write posts for X, and manage accounts, schedules and settings.

```bash
python src/cli.py dashboard
```

It opens <http://127.0.0.1:8765> in your browser. Keep the terminal open. Ctrl+C stops the dashboard: a running upload is finished first (press Ctrl+C again to stop it as well), other running work is cancelled. You can also open it from the menu of `python src/main.py`.

The first time, Home leads you through the setup. **Continue with ChatGPT** is the quickest way to a language model if you have a ChatGPT account, see [Configuration.md](./Configuration.md#chatgpt).

![The home page with Shorts to review and the next scheduled runs](./repo/dashboard-home.png)

| Option | Description |
| --- | --- |
| `--port 9000` | Use another port, for example if 8765 is taken. |
| `--no-browser` | Only start the server. |
| `--host 0.0.0.0` | Let other devices in your network connect, see [below](#other-devices). |

## Pages

- **Home**: the drafts to review, what is running, and the next scheduled runs. Rest the mouse on a draft to see it move.
- **New Short**: choose an account and a topic, or let MPV2 find one. You see every step. The work continues if you close the page, as long as the terminal is open. If something fails, **Try again** starts it once more with the same topic.
- A **draft**: watch the video, change the title, description and tags, choose who can see it, and publish it. Nothing is uploaded before you confirm it. While a draft is published, it can only be cancelled as long as it waits for other work.
- **Posts**: for X. Write a post or let the language model suggest one, then publish it.
- **Accounts**: add and edit YouTube and X accounts. The Firefox profiles on your computer are offered in a list. A YouTube account without one can only make drafts, X always needs one. For a profile in another folder, set `firefox_profile` in `config.json`. Removing an account also removes its schedules.
- **Schedules**: create Shorts or posts every day at fixed times. A YouTube schedule publishes the Short or keeps it as a draft, one for X always publishes. Schedules only run while MPV2 is open.
- **Settings**: everything in [Configuration.md](./Configuration.md) except `google_maps_scraper` and `outreach_message_body_file`, which can only be changed in `config.json`. **Check setup** tests your configuration and contacts the services you selected. From a problem, you can go straight to its setting. You also sign in and out of ChatGPT here.

![A draft with its video, texts and the choice who can see it](./repo/dashboard-draft.png)

Settings are saved in `config.json`, which has to exist. API keys and passwords that are saved are never shown again, you can only replace or remove them. The dashboard follows the light or dark theme of your system, the button at the top right changes that.

## Password

Set `dashboard_password` in `config.json` or on the Settings page, and the dashboard always asks for it. After five wrong passwords, an address has to wait a minute. Changing the password on the Settings page logs out all other browsers, changing it in `config.json` logs out all of them.

## Other devices

By default, only your own computer can open the dashboard. Whoever can open it can publish with your accounts, so `--host` with any other address needs a `dashboard_password` with at least 12 characters. Otherwise the dashboard does not start.

The connection is not encrypted, so only do this in a network you trust. The dashboard answers under the IP address and the name of the computer, but not under other domain names.

If you can log in to the computer with SSH, a tunnel is the safer way. The dashboard keeps its default address, and you open <http://127.0.0.1:8765> on your own device:

```bash
ssh -L 8765:127.0.0.1:8765 user@computer
```

If you sign in with ChatGPT on another device than the one MPV2 runs on, the last page cannot be loaded. The dashboard has a field where you paste its address instead.

To run it in a container, see [Docker.md](./Docker.md).
