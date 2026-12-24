# Outreach

Outreach finds local businesses on Google Maps, looks for an email address on their websites and sends each of them your message.

## Setup

1. Install [Go](https://go.dev/dl/). MPV2 uses it once, to build the [Google Maps scraper](https://github.com/gosom/google-maps-scraper). The scraper also downloads a browser when it runs for the first time.
2. Fill out these values in your `config.json`:

```json
{
  "google_maps_scraper_niche": "hotels in zurich",
  "scraper_timeout": 300,
  "outreach_message_subject": "A question for {{COMPANY_NAME}}",
  "outreach_message_body_file": "outreach_message.html",
  "outreach_max_emails": 50,
  "outreach_email_pause": 10,
  "email": {
    "smtp_server": "smtp.gmail.com",
    "smtp_port": 587,
    "username": "you@gmail.com",
    "password": "Your app password"
  }
}
```

3. Create the file from `outreach_message_body_file` in the root directory of the project. It must be HTML, saved as UTF-8. `{{COMPANY_NAME}}` is replaced with the name of the business:

```html
<p>Hello {{COMPANY_NAME}},</p>
<p>I found your website and have a question...</p>
```

Gmail needs an [app password](https://support.google.com/accounts/answer/185833), your normal password is rejected.

## What happens in a run

1. MPV2 checks the configuration and the message. If something is missing, it stops before anything is scraped.
2. The scraper runs for up to `scraper_timeout` seconds. Businesses found by then are used. Results of earlier runs are deleted first.
3. MPV2 downloads the website of every business and uses the first suitable email address. Automated and placeholder addresses such as `noreply@` or `user@example.com` are ignored, and no address is used twice.
4. You see the list of all recipients. Nothing is sent unless you answer `yes`.
5. The emails are sent one by one, with a pause of `outreach_email_pause` seconds. A run sends at most `outreach_max_emails`. The next run goes on with the rest.

## Who is not contacted again

MPV2 remembers in `.mp/outreach.json` whom it has contacted, and never writes to the same address twice. If your message does not tell how to opt out, a sentence about it is added at the end.

MPV2 does not read your inbox. If somebody asks you to stop, add the address yourself:

```bash
python src/cli.py outreach opt-out info@example.com
# Everyone at this domain
python src/cli.py outreach opt-out @example.com
# Who was contacted, and who opted out
python src/cli.py outreach contacts
```

If `.mp/outreach.json` is damaged, nothing is sent until you repair it.

## Results

The businesses and the addresses that were found are in `.mp/scraper_results.csv`. Copy this file if you want to keep it: the next run replaces it, and MPV2 deletes it with its temporary files after a day.

> **Note:** Unsolicited commercial email is restricted or forbidden in many countries. Only confirm if you are allowed to contact the businesses on the list.

## Troubleshooting

| Message | What to do |
| --- | --- |
| `Email body not found` | Create the file, or change `outreach_message_body_file`. |
| `The SMTP server rejected your login` | Check `username` and `password`. Use an app password for Gmail. |
| `No businesses found` | Try another `google_maps_scraper_niche` or a longer `scraper_timeout`. Google Maps changes often, which can break the scraper. |
| `Connection lost while sending` | This email may or may not have arrived, so MPV2 does not send it again. |
