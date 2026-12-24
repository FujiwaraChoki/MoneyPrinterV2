"""Sends the emails of the hosted version."""

import os
import smtplib
import ssl

from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

TIMEOUT_SECONDS = 15


class MailError(RuntimeError):
    """Raised when an email cannot be sent. The details are only for the log."""


@dataclass(frozen=True)
class Mailer:
    """The account that emails are sent from."""

    host: str
    port: int
    username: str
    password: str
    sender: str

    @classmethod
    def from_environment(cls) -> "Mailer":
        """
        Reads the account from the environment.

        Returns:
            mailer (Mailer): The account

        Raises:
            MailError: If it is not complete
        """
        values = {
            name: os.environ.get(f"MPV2_SMTP_{name.upper()}", "").strip()
            for name in ("host", "port", "username", "password", "sender")
        }
        missing = [f"MPV2_SMTP_{name.upper()}" for name in ("host", "username", "password") if not values[name]]
        if missing:
            raise MailError(f"Nobody could sign up without emails. Set {', '.join(missing)}.")
        port = values["port"] or "587"
        if not port.isdecimal():
            raise MailError("MPV2_SMTP_PORT must be a number.")
        return cls(values["host"], int(port), values["username"], values["password"],
                   values["sender"] or values["username"])

    def send(self, recipient: str, subject: str, text: str) -> None:
        """
        Sends an email. The connection is always encrypted.

        Args:
            recipient (str): A checked address
            subject (str): The subject
            text (str): The text

        Returns:
            None

        Raises:
            MailError: If the server does not take it
        """
        message = EmailMessage()
        message["From"] = formataddr(("MoneyPrinter", self.sender))
        message["To"] = recipient
        message["Subject"] = subject
        message["Date"] = formatdate()
        message["Message-ID"] = make_msgid(domain=self.sender.rpartition("@")[2])
        # Nobody's holiday notice should answer
        message["Auto-Submitted"] = "auto-generated"
        message.set_content(text)

        context = ssl.create_default_context()
        try:
            if self.port == 465:
                connection = smtplib.SMTP_SSL(self.host, self.port, timeout=TIMEOUT_SECONDS, context=context)
            else:
                connection = smtplib.SMTP(self.host, self.port, timeout=TIMEOUT_SECONDS)
            with connection:
                if self.port != 465:
                    connection.starttls(context=context)
                connection.login(self.username, self.password)
                connection.send_message(message)
        except (OSError, smtplib.SMTPException) as err:
            raise MailError(f"{type(err).__name__}: {err}") from err


def write_link_mail(url: str, is_new: bool) -> tuple[str, str]:
    """
    Writes the email with the link to choose a password.

    Args:
        url (str): The link
        is_new (bool): Whether the recipient has no account yet

    Returns:
        mail (tuple[str, str]): The subject and the text
    """
    if is_new:
        subject = "Finish signing up for MoneyPrinter"
        intro = "Open this link to choose a password. Your account is ready after that:"
        rest = "If you did not sign up, ignore this email. No account is created."
    else:
        subject = "Choose a new MoneyPrinter password"
        intro = "Open this link to choose a new password for your account:"
        rest = "If you did not ask for this, ignore this email. Your password stays the same."
    return subject, f"{intro}\n\n{url}\n\nThe link works once, for one hour.\n\n{rest}\n"
