import csv
import glob
import html
import io
import os
import platform
import re
import shutil
import smtplib
import ssl
import subprocess
import time
import zipfile

from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from urllib.parse import quote, unquote

import requests

from cache import get_results_cache_path
from config import (
    ROOT_DIR,
    get_email_credentials,
    get_google_maps_scraper_niche,
    get_google_maps_scraper_zip_url,
    get_outreach_email_pause,
    get_outreach_max_emails,
    get_outreach_message_body_file,
    get_outreach_message_subject,
    get_scraper_timeout,
)
from contacts import ContactsError, add_contacted, get_block_reason, remove_contacted
from status import error, info, question, success, warning

# Seconds to wait for a connection, then for each read.
REQUEST_TIMEOUT = (5, 10)
SMTP_TIMEOUT = 30
# Seconds the scraper gets to flush its results after being asked to stop.
SCRAPER_STOP_TIMEOUT = 10
# Limits for downloading a single website.
MAX_PAGE_SECONDS = 20
MAX_PAGE_BYTES = 3_000_000

OPT_OUT_LINE = (
    'If you do not want to hear from me again, reply with "unsubscribe" and I will not '
    "contact you anymore."
)

# A body with one of these words already tells the reader how to opt out
OPT_OUT_PATTERN = re.compile(
    r"unsubscri|opt[\s-]?out|abmeld|abbestell|austragen|d[ée]sinscri|d[ée]sabonn|disiscri"
    r"|darse de baja|cancelar\s+(?:la\s+)?suscripci|descadastr|uitschrijven|afmelden|"
    r"do(?:n't| not) (?:want|wish) to (?:receive|hear)",
    re.IGNORECASE,
)

EMAIL_PATTERN = re.compile(
    r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._+-]{1,64}"
    r"@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}\b"
)

# Compared after removing dots, dashes and underscores, so "no-reply" is covered.
JUNK_LOCAL_PARTS = {
    "abuse", "bounce", "bounces", "hostmaster", "mailerdaemon", "postmaster",
    "root", "webmaster",
    # Placeholders used in templates and form fields
    "example", "filler", "name", "someone", "user", "username",
    "youremail", "yourname",
}
JUNK_LOCAL_PREFIXES = ("noreply", "donotreply")

# Subdomains are covered as well.
JUNK_DOMAINS = {
    "company.com", "domain.com", "email.com", "example.com", "example.net",
    "example.org", "mysite.com", "sentry.io", "test.com", "website.com",
    "wixpress.com", "yourcompany.com", "yourdomain.com", "yoursite.com",
}

# "logo@2x.png" looks like an address. Reserved TLDs never receive mail.
JUNK_TLDS = {
    "avif", "bmp", "css", "gif", "htm", "html", "ico", "jpeg", "jpg", "js",
    "json", "pdf", "php", "png", "svg", "tiff", "webp", "woff",
    "example", "invalid", "local", "localhost", "test",
}


class OutreachError(RuntimeError):
    """
    Raised when an outreach run cannot start or continue.
    """


def is_contactable_email(email: str) -> bool:
    """
    Checks whether an address found on a website is worth writing to.

    Args:
        email (str): The address to check

    Returns:
        contactable (bool): False for malformed, automated and placeholder addresses
    """
    email = email.strip().lower()
    if not EMAIL_PATTERN.fullmatch(email):
        return False

    local, domain = email.split("@")
    if local.startswith(".") or local.endswith(".") or ".." in local:
        return False

    name = re.sub(r"[._-]", "", local.split("+")[0])
    if name in JUNK_LOCAL_PARTS or name.startswith(JUNK_LOCAL_PREFIXES):
        return False

    labels = domain.split(".")
    if labels[-1] in JUNK_TLDS:
        return False

    return not any(".".join(labels[i:]) in JUNK_DOMAINS for i in range(len(labels)))


def extract_emails(text: str) -> list[str]:
    """
    Finds the contactable email addresses in a page or a CSV field.

    Args:
        text (str): HTML or plain text

    Returns:
        emails (list[str]): Unique lowercase addresses, in order of appearance
    """
    # Addresses are often written as &#64;, %40 or \u0040 to hide them from bots.
    text = re.sub(
        r"\\u([0-9a-fA-F]{4})", lambda match: chr(int(match.group(1), 16)), text
    )
    text = unquote(html.unescape(text))

    emails = [match.strip(".-").lower() for match in EMAIL_PATTERN.findall(text)]
    return list(dict.fromkeys(filter(is_contactable_email, emails)))


def html_to_text(body: str) -> str:
    """
    Creates the plain text alternative of an HTML email.

    Args:
        body (str): The HTML body

    Returns:
        text (str): The text without markup
    """
    body = re.sub(r"(?is)<(head|style|script)\b.*?</\1>", "", body)
    body = re.sub(r"(?i)<br\s*/?>|</(p|div|h[1-6]|li|tr)>", "\n", body)
    text = html.unescape(re.sub(r"<[^>]+>", "", body))
    lines = [" ".join(line.split()) for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def add_opt_out_line(body: str) -> str:
    """
    Tells the reader how to opt out, unless the message already does.

    Args:
        body (str): The HTML body

    Returns:
        body (str): The HTML body with a way to opt out
    """
    if OPT_OUT_PATTERN.search(html_to_text(body)):
        return body

    line = f'<p style="font-size: 12px; color: #666666">{html.escape(OPT_OUT_LINE, quote=False)}</p>\n'
    ending = re.search(r"</body\s*>|</html\s*>", body, re.IGNORECASE)
    position = ending.start() if ending else len(body)

    return body[:position] + line + body[position:]


class Outreach:
    """
    Class that houses the methods to reach out to businesses.
    """

    def __init__(self) -> None:
        """
        Constructor for the Outreach class.

        Returns:
            None
        """
        # Set niche
        self.niche = (get_google_maps_scraper_niche() or "").strip()

        # Set email credentials
        self.email_creds = get_email_credentials() or {}

        # Seconds between two emails, see run()
        self.email_pause = 0

    def _find_scraper_dir(self) -> str:
        """
        Finds the extracted source of the scraper.

        Returns:
            path (str): The directory, or an empty string if there is none
        """
        for candidate in sorted(
            glob.glob(os.path.join(glob.escape(ROOT_DIR), "google-maps-scraper-*"))
        ):
            if os.path.exists(os.path.join(candidate, "go.mod")):
                return candidate
        return ""

    def _get_binary_path(self) -> str:
        """
        Gets the path of the built scraper.

        Returns:
            path (str): The path to the scraper binary
        """
        extension = ".exe" if platform.system() == "Windows" else ""
        return os.path.join(ROOT_DIR, f"google-maps-scraper{extension}")

    def is_go_installed(self) -> bool:
        """
        Check if go is installed.

        Returns:
            bool: True if go is installed and works, False otherwise.
        """
        go_path = shutil.which("go")
        if not go_path:
            return False

        try:
            return subprocess.run([go_path, "version"], timeout=30).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    def unzip_file(self, zip_link: str) -> None:
        """
        Download and unzip the scraper.

        Args:
            zip_link (str): The link to the zip file.

        Returns:
            None
        """
        if self._find_scraper_dir():
            info(" => Scraper already unzipped. Skipping unzip.")
            return

        response = requests.get(zip_link, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()

        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            for member in archive.namelist():
                if ".." in member or member.startswith("/"):
                    warning(f"Skipping suspicious path in archive: {member}")
                    continue
                archive.extract(member, ROOT_DIR)

    def build_scraper(self) -> None:
        """
        Build the scraper.

        Returns:
            None
        """
        binary_path = self._get_binary_path()
        if os.path.exists(binary_path):
            info(" => Scraper already built. Skipping build.")
            return

        scraper_dir = self._find_scraper_dir()
        if not scraper_dir:
            raise OutreachError(
                "Could not locate extracted google-maps-scraper directory."
            )

        subprocess.run(["go", "mod", "download"], cwd=scraper_dir, check=True)
        subprocess.run(["go", "build"], cwd=scraper_dir, check=True)

        built_binary = os.path.join(scraper_dir, os.path.basename(binary_path))
        if not os.path.exists(built_binary):
            raise OutreachError(f"Expected built scraper binary at: {built_binary}")

        os.replace(built_binary, binary_path)

    def run_scraper(self, args: list[str], timeout: float = 300) -> None:
        """
        Run the scraper with the specified arguments.

        Args:
            args (list[str]): The arguments to run the scraper with.
            timeout (float): The seconds to let the scraper run for.

        Returns:
            None
        """
        info(f" => Running scraper for up to {timeout} seconds...")
        process = subprocess.Popen([self._get_binary_path(), *args], cwd=ROOT_DIR)

        try:
            if process.wait(timeout=float(timeout)) == 0:
                success(" => Scraper finished successfully.")
            else:
                warning(f" => Scraper finished with exit code {process.returncode}.")
        except subprocess.TimeoutExpired:
            # Not a failure: v0.9.7 keeps running after its last result, and
            # writes each result to the file as soon as it is found.
            info(" => Scraper time is up. Using what it found so far.")
        finally:
            if process.poll() is None:
                # A plain kill would leave the scraper's browser running.
                process.terminate()
                try:
                    process.wait(timeout=SCRAPER_STOP_TIMEOUT)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()

    def scrape(self, output_path: str) -> None:
        """
        Scrape the businesses of the niche into a new results file.

        Args:
            output_path (str): The path of the CSV file to write.

        Returns:
            None
        """
        # Results of an earlier run must never be mistaken for the ones of this run.
        if os.path.exists(output_path):
            os.remove(output_path)
        os.makedirs(os.path.dirname(output_path), exist_ok=True)

        niche_path = os.path.join(ROOT_DIR, "niche.txt")
        try:
            with open(niche_path, "w", encoding="utf-8") as file:
                file.write(self.niche + "\n")

            self.run_scraper(
                ["-input", niche_path, "-results", output_path],
                timeout=get_scraper_timeout(),
            )
        finally:
            if os.path.exists(niche_path):
                os.remove(niche_path)

        if not os.path.exists(output_path):
            raise OutreachError(
                f"Scraper output not found at {output_path}. "
                "Check the scraper output above and your configuration."
            )

    def get_items_from_file(self, file_name: str) -> list[dict]:
        """
        Read the scraped businesses from a CSV file.

        Args:
            file_name (str): The name of the file to read from.

        Returns:
            items (list[dict]): One dictionary per business, keyed by column name.
        """
        with open(file_name, "r", newline="", encoding="utf-8", errors="replace") as file:
            reader = csv.DictReader(file, restval="")
            columns = reader.fieldnames
            # The scraper creates the file first and writes the header with the
            # first result, so an empty file means that nothing was found.
            if columns is None:
                return []

            missing = {"title", "website"} - set(columns)
            if missing:
                raise OutreachError(
                    f"Scraper output has no column named {' or '.join(sorted(missing))}. "
                    f"Columns: {', '.join(columns)}"
                )

            items = list(reader)

        for item in items:
            item.pop(None, None)
        return items

    def save_items_to_file(self, items: list[dict], file_name: str) -> None:
        """
        Write the businesses, including the emails that were found, to a CSV file.

        Args:
            items (list[dict]): The businesses to write.
            file_name (str): The name of the file to write to.

        Returns:
            None
        """
        with open(file_name, "w", newline="", encoding="utf-8") as file:
            writer = csv.DictWriter(file, fieldnames=list(items[0]))
            writer.writeheader()
            writer.writerows(items)

    def fetch_website(self, website: str) -> str:
        """
        Download the page of a business.

        Args:
            website (str): The URL of the website.

        Returns:
            page (str): The HTML, or an empty string if the page is not available.
        """
        deadline = time.monotonic() + MAX_PAGE_SECONDS
        try:
            with requests.get(website, timeout=REQUEST_TIMEOUT, stream=True) as response:
                if response.status_code != 200:
                    warning(
                        f" => Website {website} returned HTTP {response.status_code}. Skipping..."
                    )
                    return ""

                content = b""
                for chunk in response.iter_content(8192):
                    content += chunk
                    if len(content) >= MAX_PAGE_BYTES or time.monotonic() > deadline:
                        break
        except (requests.RequestException, ValueError) as err:
            warning(f" => Website {website} is not reachable: {err}")
            return ""

        # Email addresses are ASCII, so the declared charset does not matter.
        return content.decode("utf-8", errors="replace")

    def find_email(self, item: dict) -> str:
        """
        Find the email address of a business.

        Args:
            item (dict): The business, as returned by get_items_from_file.

        Returns:
            email (str): The address, or an empty string if none was found.
        """
        # Newer scraper versions can collect emails themselves; v0.9.7 cannot.
        emails = extract_emails(item.get("emails") or "")

        website = item["website"].strip()
        if not emails and website.startswith(("http://", "https://")):
            emails = extract_emails(self.fetch_website(website))

        return emails[0] if emails else ""

    def collect_recipients(self, items: list[dict], limit: int | None = None) -> list[dict]:
        """
        Find an email address for every business and set it as item["email"]. Stops as soon
        as there are enough recipients.

        Args:
            items (list[dict]): The scraped businesses.
            limit (int | None): The maximum amount of recipients.

        Returns:
            recipients (list[dict]): "company" and "email" of each business to
                contact. Every address appears only once, and nobody is on the list who
                was contacted before or opted out.
        """
        recipients = {}
        for number, item in enumerate(items):
            item["email"] = ""
            if limit is not None and len(recipients) >= limit:
                if items[number - 1]["email"]:
                    info(
                        f" => Reached the limit of {limit} emails per run (outreach_max_emails). "
                        f"Leaving out the other {len(items) - number} businesses."
                    )
                continue

            # Control characters would break the subject header and the terminal.
            company = " ".join(re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", item["title"]).split())
            item["email"] = self.find_email(item)

            if not item["email"]:
                warning(f" => No email found for {company}. Skipping...")
            elif item["email"] in recipients:
                info(f" => {item['email']} is already on the list. Skipping {company}...")
            elif reason := get_block_reason(item["email"]):
                info(f" => {item['email']} {reason}. Skipping {company}...")
            else:
                recipients[item["email"]] = {"company": company, "email": item["email"]}

        return list(recipients.values())

    def confirm_recipients(self, recipients: list[dict], subject: str) -> bool:
        """
        Show who will be contacted and ask for permission to send.

        Args:
            recipients (list[dict]): The recipients to show.
            subject (str): The subject template of the message.

        Returns:
            confirmed (bool): True only if the user explicitly answered yes.
        """
        info(f" => Subject: {subject}")
        info(f" => {len(recipients)} recipient(s):")
        for number, recipient in enumerate(recipients, start=1):
            print(f"    {number}. {recipient['email']} ({recipient['company']})")

        try:
            answer = question(
                "Send the email to everyone on this list? Only confirm if you are "
                "allowed to contact them. (Yes/No): "
            )
        except EOFError:
            return False

        return answer.strip().lower() in ("y", "yes")

    def connect_smtp(self) -> smtplib.SMTP:
        """
        Open an encrypted connection to the configured SMTP server and log in.

        Returns:
            connection (smtplib.SMTP): The logged in connection.
        """
        host = self.email_creds["smtp_server"]
        port = int(self.email_creds["smtp_port"])
        context = ssl.create_default_context()

        # Port 465 expects TLS right away, all others upgrade using STARTTLS.
        if port == 465:
            connection = smtplib.SMTP_SSL(host, port, timeout=SMTP_TIMEOUT, context=context)
        else:
            connection = smtplib.SMTP(host, port, timeout=SMTP_TIMEOUT)

        try:
            if port != 465:
                connection.starttls(context=context)
            connection.login(self.email_creds["username"], self.email_creds["password"])
        except BaseException:
            connection.close()
            raise

        return connection

    def _is_alive(self, connection: smtplib.SMTP) -> bool:
        """
        Check whether the server still answers.

        Args:
            connection (smtplib.SMTP): The connection.

        Returns:
            alive (bool): False if a new connection is needed.
        """
        try:
            return connection.noop()[0] == 250
        except (smtplib.SMTPException, OSError):
            return False

    def _is_dead_address(self, err: smtplib.SMTPException, email: str) -> bool:
        """
        Check whether trying an address again makes no sense. Repeating it would only
        harm the reputation of the sender.

        Args:
            err (smtplib.SMTPException): The answer of the server.
            email (str): The address.

        Returns:
            dead (bool): True if the server permanently refused this recipient.
        """
        if not isinstance(err, smtplib.SMTPRecipientsRefused):
            return False
        return err.recipients.get(email, (0, b""))[0] >= 500

    def _load_limits(self) -> tuple[int, float]:
        """
        Load the limits for sending.

        Returns:
            limits (tuple[int, float]): The maximum amount of emails of a run and the
                seconds between two of them.
        """
        max_emails = get_outreach_max_emails()
        pause = get_outreach_email_pause()

        if type(max_emails) is not int or max_emails < 1:
            raise OutreachError(
                '"outreach_max_emails" in config.json must be a whole number greater than 0.'
            )
        if type(pause) not in (int, float) or not 0 <= pause <= 3600:
            raise OutreachError(
                '"outreach_email_pause" in config.json must be a number of seconds from 0 to 3600.'
            )

        return max_emails, pause

    def build_message(self, recipient: dict, subject: str, body: str) -> EmailMessage:
        """
        Create the email for a business.

        Args:
            recipient (dict): The recipient, with "company" and "email".
            subject (str): The subject template.
            body (str): The HTML body template.

        Returns:
            message (EmailMessage): The message to send.
        """
        html_body = add_opt_out_line(body).replace("{{COMPANY_NAME}}", html.escape(recipient["company"]))

        message = EmailMessage()
        message["Subject"] = subject.replace("{{COMPANY_NAME}}", recipient["company"])
        message["From"] = self.email_creds["username"]
        message["To"] = recipient["email"]
        message["Date"] = formatdate(localtime=True)
        message["Message-ID"] = make_msgid(
            domain=self.email_creds["username"].split("@")[-1]
        )
        # Mail apps show this as an unsubscribe button. The answer arrives as an email.
        subject_line = quote(f"unsubscribe {recipient['email']}")
        message["List-Unsubscribe"] = (
            f"<mailto:{self.email_creds['username']}?subject={subject_line}>"
        )
        message.set_content(html_to_text(html_body))
        message.add_alternative(html_body, subtype="html")
        return message

    def send_emails(self, recipients: list[dict], subject: str, body: str) -> int:
        """
        Send the message to all recipients using one SMTP connection, with a pause between
        the emails. Everyone is remembered before the email is sent, so that nobody can
        get it twice, whatever happens.

        Args:
            recipients (list[dict]): The confirmed recipients.
            subject (str): The subject template.
            body (str): The HTML body template.

        Returns:
            sent (int): The amount of emails the server accepted.
        """
        sent = 0
        is_first = True
        connection = self.connect_smtp()
        try:
            for recipient in recipients:
                # The user may have added an opt-out in the meantime
                if reason := get_block_reason(recipient["email"]):
                    info(f" => {recipient['email']} {reason}. Skipping...")
                    continue

                if not is_first:
                    time.sleep(self.email_pause)
                is_first = False

                # Servers close a connection that is idle during a long pause
                if connection is not None and not self._is_alive(connection):
                    connection.close()
                    connection = None
                if connection is None:
                    connection = self.connect_smtp()

                info(f" => Sending email to {recipient['email']}...")
                message = self.build_message(recipient, subject, body)
                add_contacted(recipient["email"], recipient["company"])
                try:
                    connection.send_message(message)
                except (
                    smtplib.SMTPRecipientsRefused,
                    smtplib.SMTPResponseException,
                ) as err:
                    if not self._is_dead_address(err, recipient["email"]):
                        remove_contacted(recipient["email"])
                    error(f" => {recipient['email']} was not accepted: {err}")
                    if connection.sock is None:  # closed by smtplib after a 421 reply
                        connection = None
                except OSError as err:
                    # The server may have taken the message before the connection
                    # broke, so trying again could deliver it twice.
                    error(f" => Connection lost while sending to {recipient['email']}: {err}")
                    connection.close()
                    connection = None
                else:
                    sent += 1
                    success(f" => Sent email to {recipient['email']}")
        finally:
            if connection is not None:
                try:
                    connection.quit()
                except (smtplib.SMTPException, OSError):
                    connection.close()

        return sent

    def load_message(self) -> tuple[str, str]:
        """
        Check everything that is needed to send emails and load the message.

        Returns:
            message (tuple[str, str]): The subject and the HTML body templates.
        """
        if not self.niche:
            raise OutreachError('"google_maps_scraper_niche" is empty in config.json.')

        for key in ("smtp_server", "smtp_port", "username", "password"):
            if not self.email_creds.get(key):
                raise OutreachError(f'"{key}" is empty in the "email" section of config.json.')
        if not str(self.email_creds["smtp_port"]).isdigit():
            raise OutreachError(
                '"smtp_port" in the "email" section of config.json must be a number.'
            )
        if "@" not in self.email_creds["username"]:
            raise OutreachError(
                '"username" in the "email" section of config.json must be a full email address.'
            )

        try:
            has_time_to_scrape = float(get_scraper_timeout()) > 0
        except (TypeError, ValueError):
            has_time_to_scrape = False
        if not has_time_to_scrape:
            raise OutreachError(
                '"scraper_timeout" in config.json must be a number of seconds greater than 0. '
                "The scraper never stops by itself, so there is no value for unlimited time."
            )

        subject = " ".join((get_outreach_message_subject() or "").split())
        if not subject:
            raise OutreachError('"outreach_message_subject" is empty in config.json.')

        body_file = get_outreach_message_body_file()
        if not body_file:
            raise OutreachError('"outreach_message_body_file" is empty in config.json.')

        body_path = os.path.join(ROOT_DIR, os.path.expanduser(body_file))
        if not os.path.isfile(body_path):
            raise OutreachError(
                f"Email body not found at {body_path}. Create this HTML file or change "
                '"outreach_message_body_file" in config.json.'
            )

        try:
            with open(body_path, "r", encoding="utf-8") as file:
                body = file.read()
        except UnicodeDecodeError as err:
            raise OutreachError(f"Email body {body_path} is not saved as UTF-8.") from err
        if not body.strip():
            raise OutreachError(f"Email body {body_path} is empty.")

        return subject, body

    def run(self) -> None:
        """
        Scrape businesses, find their email addresses and contact them.

        Returns:
            None
        """
        # Check everything the user can fix before spending minutes on scraping
        subject, body = self.load_message()
        max_emails, self.email_pause = self._load_limits()
        # Fails if the list of opt-outs is broken
        get_block_reason("")

        if not os.path.exists(self._get_binary_path()):
            if not self.is_go_installed():
                raise OutreachError(
                    "Go is not installed. Please install it from https://go.dev/dl/ and try again."
                )
            self.unzip_file(get_google_maps_scraper_zip_url())
        self.build_scraper()

        output_path = get_results_cache_path()
        self.scrape(output_path)

        items = self.get_items_from_file(output_path)
        if not items:
            warning(f' => No businesses found for "{self.niche}".')
            return
        success(f" => Scraped {len(items)} items.")

        recipients = self.collect_recipients(items, max_emails)
        self.save_items_to_file(items, output_path)
        if not recipients:
            warning(" => No new email addresses found. Nothing to send.")
            return

        if not self.confirm_recipients(recipients, subject):
            info(f" => No emails sent. The results are saved at {output_path}")
            return

        sent = self.send_emails(recipients, subject, body)
        success(f" => Sent {sent} of {len(recipients)} emails.")

    def start(self) -> None:
        """
        Start the outreach process. Problems are reported, not raised.

        Returns:
            None
        """
        try:
            self.run()
        except smtplib.SMTPAuthenticationError as err:
            error(
                f" => The SMTP server rejected your login: {err}. "
                "Gmail needs an app password instead of your account password."
            )
        except (
            OutreachError,
            ContactsError,
            OSError,  # includes requests and smtplib errors
            csv.Error,
            subprocess.CalledProcessError,
            zipfile.BadZipFile,
        ) as err:
            error(f" => Outreach stopped: {err}")
