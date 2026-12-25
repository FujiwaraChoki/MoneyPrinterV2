# Hosting

The hosted version is one server for many people. They sign up with their email address and make Shorts in the browser. There is one at [mp.yves.computer](https://mp.yves.computer).

If you only want to use MPV2 yourself, take the [dashboard](./Dashboard.md) or [Docker](./Docker.md). Both can do more.

## What is different

| | On your computer | Hosted |
| --- | --- | --- |
| Shorts | Uploads them to YouTube | People download them |
| Posts for X, schedules, Post Bridge, outreach | Yes | No. Nothing is published from the server, it has no Firefox |
| Texts | Also Ollama, your own server and ChatGPT plans | OpenRouter with [your key](#texts-and-images), or Groq, OpenAI and OpenRouter with the key of each user |
| Images | Pexels, Gemini, OpenAI Pexels with your key, or all three with the key of each user |

OpenAI allows ChatGPT plans only in apps that people run on their own computer. Do not add them here without asking OpenAI.

## Start

You need a Linux server with Docker, a domain, a reverse proxy with HTTPS, and an email account to send from.

```bash
git clone https://github.com/FujiwaraChoki/MoneyPrinterV2.git
cd MoneyPrinterV2

docker network create mp_edge
sudo install -d -o 1000 -g 1000 -m 700 /var/lib/moneyprinter
sudo install -d -m 700 /etc/moneyprinter
sudo install -m 600 deploy/hosted/moneyprinter.env.example /etc/moneyprinter/moneyprinter.env
sudo nano /etc/moneyprinter/moneyprinter.env

sudo docker compose -f deploy/hosted/compose.yaml up -d --build
```

Connect the proxy to the network `mp_edge` and let it forward your domain to `moneyprinter:8765`. For Caddy:

```
mp.example.com {
    reverse_proxy moneyprinter:8765 {
        flush_interval -1
    }
}
```

The proxy must set `X-Forwarded-For` and end it with the address of the visitor, as Caddy and nginx (`$proxy_add_x_forwarded_for`) do. The limits against guessing passwords depend on it. Never open the port of the container to the internet.

## Limits

Set them in `moneyprinter.env`, then run the last command again.

| Variable | Default | Description |
| --- | --- | --- |
| `MPV2_MAX_USERS` | `500` | Nobody can sign up after that. |
| `MPV2_RENDER_SLOTS` | `1` | Shorts that are rendered at the same time. The others wait in a queue. |
| `MPV2_RENDER_CORES` | `3` | Processor cores for one Short. It runs with a low priority. |
| `MPV2_RENDER_MINUTES` | `10` | Voice, captions and rendering of one Short. It is stopped if it takes longer. |
| `MPV2_PREPARE_SLOTS` | `4` | Shorts whose texts and images are made at the same time. That only waits for other services. |
| `MPV2_PREPARE_MINUTES` | `5` | How long that may take. |
| `MPV2_SHORTS_PER_DAY` | `3` | Per user. Days start at midnight UTC, and failed Shorts do not count, except if they took too long. |
| `MPV2_SHORTS_WAITING` | `2` | Unfinished Shorts per user. |
| `MPV2_SHORTS_KEPT` | `10` | Finished Shorts per user. |
| `MPV2_USER_MEGABYTES` | `1000` | The files of one user. |
| `MPV2_ACCOUNTS` | `10` | Channels per user. |
| `MPV2_DAYS_KEPT` | `7` | Then a Short is deleted. |
| `MPV2_TOTAL_SHORTS_PER_DAY` | `40` | For all users together. |
| `MPV2_PREVIEWS_PER_DAY` | `3` | Free previews for each user, see [below](#the-first-minutes-of-a-user). |
| `MPV2_TOTAL_PREVIEWS_PER_DAY` | `40` | For all users together. Every preview needs about seven searches at Pexels. |
| `MPV2_TOTAL_PREVIEWS_PER_HOUR` | `12` | The same per hour. |
| `MPV2_TOTAL_WAITING` | `20` | The length of the queue. |
| `MPV2_TOTAL_GIGABYTES` | `20` | The files of all users. |
| `MPV2_FREE_GIGABYTES` | `10` | Nothing new is made if the disk has less space than this. |
| `MPV2_EMAILS_PER_DAY` | `200` | To people who sign up, and as many again to users who forgot their password. |

`compose.yaml` also limits the container to 4 cores and 6 GB of memory.

## Texts and images

With your own keys, people need no other accounts. Texts then come from [OpenRouter](https://openrouter.ai) and photos from [Pexels](https://www.pexels.com/api/), and the settings do not show services, models or keys. This also applies to people who entered keys before.

| Variable | Description |
| --- | --- |
| `MPV2_OPENROUTER_API_KEY` | Give the key a monthly limit. When it is reached, no more Shorts are made. |
| `MPV2_PEXELS_API_KEY` | Free. |
| `MPV2_OPENROUTER_MODEL` | `openai/gpt-6-luna`. Every model of OpenRouter that writes text, better with structured outputs. |

Set both keys or none. Without them, all users enter their own keys in the settings. `sudo docker exec moneyprinter python -m hosted test-services` writes a sentence and finds a photo.

- Pexels allows 200 requests per hour and 20,000 per month. A Short needs one to three per scene. If you [ask them](https://www.pexels.com/api/documentation/) and show the link to Pexels, they raise the limit for free. The page of a Short has that link, and the description names the photographers.
- Requests only go to providers that do not collect what users write. If OpenRouter has none for your model, no texts are written.
- If something fails, users only read that it is not their fault. The reason is in `sudo docker logs moneyprinter`.

## Emails

Every mail server with SMTP and encryption works. For Amazon SES:

1. Verify your domain under **Identities**, and add the three CNAME records it shows to your DNS.
2. Ask for production access. Until then, SES only sends to addresses you verified.
3. Create SMTP credentials under **SMTP settings**, and set `MPV2_SMTP_HOST=email-smtp.<region>.amazonaws.com`, `MPV2_SMTP_PORT=587`, `MPV2_SMTP_USERNAME`, `MPV2_SMTP_PASSWORD` and `MPV2_SMTP_SENDER`.

`sudo docker exec moneyprinter python -m hosted test-mail you@example.com` sends an email.

## Storage for the videos

Without more settings, finished videos stay on the disk of the server. With a bucket, they move there after rendering, and people watch and download them from there. The server creates a link that works for one hour, the bucket itself stays private. Thumbnails and texts stay on the server.

For Cloudflare R2, create a private bucket and an API token with **Object Read & Write** for only this bucket. Then set:

| Variable | Description |
| --- | --- |
| `MPV2_STORAGE_ENDPOINT` | `https://<account>.r2.cloudflarestorage.com`, or `https://<account>.eu.r2.cloudflarestorage.com` for a bucket in the EU. Without the name of the bucket. |
| `MPV2_STORAGE_BUCKET` | The name of the bucket. |
| `MPV2_STORAGE_ACCESS_KEY` | The Access Key ID of the token. |
| `MPV2_STORAGE_SECRET_KEY` | The Secret Access Key of the token. |
| `MPV2_STORAGE_REGION` | `auto`, which is right for R2. For Amazon S3 the region. |

`sudo docker exec moneyprinter python -m hosted test-storage` checks all of it. If the bucket cannot be reached, videos stay on the disk and the server tries again every ten minutes. **Use a bucket for only one server**: videos under `shorts/` that belong to no Short of this server are deleted.

## Subscriptions

Without more settings, everything is free. With Stripe, people need a subscription to make Shorts. The account itself and Shorts that are finished already need none.

1. Create a product with a monthly price.
2. Create a restricted key with **Write** for Checkout Sessions, Subscriptions and Customer portal, and **Read** for Prices, Products and Customers.
3. Create a webhook for `https://mp.example.com/api/billing/events` with the events `checkout.session.completed`, `customer.subscription.created`, `customer.subscription.updated` and `customer.subscription.deleted`.

| Variable | Description |
| --- | --- |
| `MPV2_STRIPE_PRICE` | The ID of the price, `price_...`. The pages show what it costs. |
| `MPV2_STRIPE_SECRET_KEY` | The restricted key, `rk_...`. |
| `MPV2_STRIPE_WEBHOOK_SECRET` | The signing secret of the webhook, `whsec_...`. |
| `MPV2_STRIPE_TAX` | `1` to add taxes to the price with Stripe Tax. It first needs your address, the places where you are registered and a tax category for the product. Where you are not registered, it adds nothing. |
| `MPV2_SHORTS_PER_MONTH` | `60`. Per paid month, the limit per day stays as well. |

`sudo docker exec moneyprinter python -m hosted test-billing` asks Stripe for the price.

The page for paying shows the name and the logo of MoneyPrinter. Receipts, invoices and the page for cancelling show those of the Stripe account.

People pay, change their card and cancel on pages of Stripe. The server never trusts an event, it only asks Stripe again. It also ignores everything it did not create itself, so the Stripe account may sell other products. Deleting or blocking a user ends the subscription right away, without a refund. If Stripe cannot be reached, the account is not deleted.

## The first page

Visitors see `src/hosted/landing/index.html` at `/`, people who are logged in see the app. The app is always at `/app`.

The page draws a printing press with WebGL. It shows the topic a visitor types, takes the limits from your settings, and hands the topic over to the new account. Without WebGL there is a picture of the press instead, and nothing moves for people who turned animations off. All of it comes from your server: [three.js](https://threejs.org) (MIT), the font Instrument Sans (OFL), and three Shorts that MoneyPrinter rendered.

## The first minutes of a user

If the server has its [own keys](#texts-and-images), new users come to `/start` after signing up. They answer four questions, and the press makes a preview of their first Short: the real script, the real photos and the real voice, played by the browser. Nothing is rendered, so a preview takes about 25 seconds and hardly any computing time, also for people who have not paid yet. The Short they print afterwards is made of the same parts.

Previews cost you requests to the language model and to Pexels. This is why there are limits per user and for everybody. Whoever reaches one sees when it goes on, and can still subscribe and use the app. A preview is deleted together with the Shorts, after `MPV2_DAYS_KEPT` days.

## Looking after it

```bash
sudo docker exec moneyprinter python -m hosted users
sudo docker exec moneyprinter python -m hosted block somebody@example.com
sudo docker exec moneyprinter python -m hosted unblock somebody@example.com
sudo docker exec moneyprinter python -m hosted delete somebody@example.com
sudo docker logs moneyprinter
```

Update with `git pull`, then `up -d --build` again. Shorts in the queue are lost, finished ones stay.

## Data

Everything except the videos in a [bucket](#storage-for-the-videos) is in `/var/lib/moneyprinter`: `users.db` with the addresses and the hashes of the passwords, and one folder per user in `users/`. If users bring their own API keys, **the keys are in there as plain text**, because the server needs them to call the services. Only the user of the container can read the folder. Protect the server and its backups accordingly.

You are responsible for the data of the people who sign up, and for what the laws in your country ask of you. The page **What is stored** describes what the software does, change it in `src/web/static/js/hosted.js` if you do something else.

MPV2 has the license [AGPL-3.0](../LICENSE). If you change the code and let others use it over the internet, you must offer them your version. Set `MPV2_SOURCE_URL` to it.
