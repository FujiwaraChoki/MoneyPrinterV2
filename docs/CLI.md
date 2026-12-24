# Command line

`python src/cli.py` does everything without a menu and without asking questions, for your own scripts and for computers without a screen. `--help` works after every command.

```bash
# Add an account, make a Short and look at it
python src/cli.py accounts add --platform youtube --nickname "Space" --niche "space facts"
python src/cli.py short create --account ACCOUNT_ID --topic "Why honey never spoils"
python src/cli.py drafts list

# Upload it
python src/cli.py drafts publish DRAFT_ID --visibility private
```

## Commands

| Command | Description |
| --- | --- |
| `accounts list [--platform youtube\|twitter]` | List the accounts and their IDs. |
| `accounts add --platform P --nickname NAME` | Add an account. YouTube also needs `--niche`, Twitter needs `--topic`. Optional: `--firefox-profile DIR` (default: the one in `config.json`, YouTube drafts work without any), `--language` (default: English), `--channel-id`, `--persona`. |
| `accounts edit ID` | Change an account, with the same options. An empty `--persona` or `--channel-id` removes it, for YouTube also an empty `--firefox-profile`. |
| `accounts remove ID` | Remove an account and its schedules. |
| `chatgpt login [--new] [--no-browser]` | Sign in with ChatGPT and write texts with your plan, see [Configuration.md](./Configuration.md#chatgpt). `--new` uses another ChatGPT account than before, `--no-browser` only shows the address to open. |
| `chatgpt status` | Show who is signed in, and the models of the plan. |
| `chatgpt logout` | Sign out. |
| `short create --account ID [--topic TEXT]` | Create a Short and save it as a draft. Without a topic, the language model finds one. `--publish` uploads it right away, `--visibility` says who can see it, `--model` uses another language model. |
| `drafts list [--status STATUS]` | List the drafts. The status is `draft`, `publishing`, `published` or `failed`. |
| `drafts show ID` | Show a draft with its script and the path of the video. |
| `drafts edit ID` | Change `--title`, `--description` or `--tags a,b,c`. Not possible while it is published or afterwards. |
| `drafts publish ID [--visibility unlisted\|private\|public]` | Upload a draft to YouTube, and cross-post it if `auto_crosspost` is on. If an earlier upload was interrupted, the first attempt fails with a warning, because the video may be online already. |
| `drafts delete ID` | Delete a draft and its video from this computer. |
| `tweet create --account ID [--publish]` | Write a post for X and print it. It is only posted with `--publish`. |
| `tweet publish --account ID --text TEXT` | Post this text. More than 280 characters are refused. |
| `schedule list` | List the schedules. |
| `schedule add --account ID --times 10:00,16:00` | Run every day at these times. **It publishes without asking.** `--mode draft` only creates YouTube drafts. |
| `schedule edit ID` | Change `--times` or `--mode`, or use `--disable` and `--enable`. |
| `schedule remove ID` | Remove a schedule. |
| `schedule run` | Run all schedules at their times until Ctrl+C. Use this if you do not keep the menu or the dashboard open. |
| `schedule run ID` | Run one schedule right now, once. |
| `outreach opt-out ADDRESS` | Never contact this address again. `@domain.com` is for everyone there. |
| `outreach contacts` | List who was contacted and who opted out. |
| `dashboard [--host HOST] [--port PORT] [--no-browser]` | Start the [dashboard](./Dashboard.md). |
| `doctor` | Check the installation and the configuration. |

## For scripts

Put `--json` after the action to get JSON on stdout. All other messages go to stderr then, and an error is `{"error": "..."}`.

```bash
python src/cli.py drafts list --status draft --json
```

| Exit code | Meaning |
| --- | --- |
| `0` | Done |
| `1` | Failed |
| `2` | Wrong arguments or values |
| `3` | There is no account, draft or schedule with this ID |
| `130` | Stopped with Ctrl+C |

Only one thing is generated or published at a time, also across several terminals. A second command waits until the first one is finished.

## cron.py

`python src/cron.py youtube ACCOUNT_ID [model]` and `python src/cron.py twitter ACCOUNT_ID [model]` create and publish one Short or post. You can use them in the scheduler of your system, for example cron. `python src/cron.py schedule SCHEDULE_ID [model]` runs a schedule of MPV2 once.
