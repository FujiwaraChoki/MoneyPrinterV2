"""
Who uses the hosted version: users, sessions, links from emails and what was used today.

Passwords are only stored as scrypt hashes, sessions and links only as SHA-256 hashes. A
copy of the database lets nobody log in.
"""

import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import threading
import time

from datetime import datetime, timezone

MIN_PASSWORD_LENGTH = 10
MAX_PASSWORD_LENGTH = 200

SESSION_SECONDS = 30 * 24 * 60 * 60
LINK_SECONDS = 60 * 60

# 32 MB and about 60 ms per password
SCRYPT = {"n": 2**15, "r": 8, "p": 1, "maxmem": 64 * 1024 * 1024, "dklen": 32}

EMAIL_PATTERN = re.compile(r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@(?:[a-z0-9-]{1,63}\.)+[a-z][a-z0-9-]{1,62}")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    email TEXT NOT NULL,
    mailbox TEXT NOT NULL UNIQUE,
    password TEXT NOT NULL,
    created INTEGER NOT NULL,
    seen INTEGER NOT NULL,
    is_blocked INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    expires INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_of_user ON sessions (user_id);
CREATE TABLE IF NOT EXISTS links (
    id TEXT PRIMARY KEY,
    email TEXT NOT NULL,
    mailbox TEXT NOT NULL,
    expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS usage (
    user_id TEXT NOT NULL,
    day TEXT NOT NULL,
    kind TEXT NOT NULL,
    count INTEGER NOT NULL,
    PRIMARY KEY (user_id, day, kind)
);
CREATE TABLE IF NOT EXISTS subscriptions (
    user_id TEXT PRIMARY KEY,
    subscription TEXT NOT NULL,
    customer TEXT NOT NULL,
    status TEXT NOT NULL,
    starts INTEGER NOT NULL,
    ends INTEGER NOT NULL,
    is_ending INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS periods (
    user_id TEXT NOT NULL,
    starts INTEGER NOT NULL,
    count INTEGER NOT NULL,
    PRIMARY KEY (user_id, starts)
);
CREATE TABLE IF NOT EXISTS notes (
    name TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class StoreError(ValueError):
    """Raised when something is not possible. The message is shown to the user."""


def clean_email(text: str) -> str:
    """
    Checks an email address.

    Args:
        text (str): What was entered

    Returns:
        email (str): The address in lower case

    Raises:
        StoreError: If it is not one
    """
    email = text.strip().lower()
    if len(email) > 254 or not EMAIL_PATTERN.fullmatch(email):
        raise StoreError("That does not look like an email address.")
    return email


def get_mailbox(email: str) -> str:
    """
    Gets the mailbox behind an address, so that nobody gets the free limits several times
    with me+1@ and me+2@.

    Args:
        email (str): A checked address

    Returns:
        mailbox (str): The address without the part that does not matter
    """
    name, _, domain = email.partition("@")
    name = name.partition("+")[0] or name
    if domain in ("gmail.com", "googlemail.com"):
        name, domain = name.replace(".", ""), "gmail.com"
    return f"{name}@{domain}"


def check_password(password: str) -> None:
    """
    Checks that a new password is long enough.

    Args:
        password (str): The password

    Returns:
        None

    Raises:
        StoreError: If it cannot be used
    """
    if len(password) < MIN_PASSWORD_LENGTH:
        raise StoreError(f"Use at least {MIN_PASSWORD_LENGTH} characters for the password.")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise StoreError(f"Use at most {MAX_PASSWORD_LENGTH} characters for the password.")


def _today() -> str:
    """
    Gets the day the limits count for.

    Returns:
        day (str): The date in UTC
    """
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _hash_token(token: str) -> str:
    """
    Gets what is stored of a random token. It cannot be guessed, so a fast hash is enough.

    Args:
        token (str): The token

    Returns:
        digest (str): The hash
    """
    return hashlib.sha256(token.encode("utf-8", "replace")).hexdigest()


class Store:
    """The database. All methods can be called from any thread."""

    def __init__(self, path: str) -> None:
        """
        Opens the database, and creates it if needed.

        Args:
            path (str): The path of the file

        Returns:
            None
        """
        self._lock = threading.RLock()
        # Each one needs memory, so a wave of logins has to wait
        self._hashing = threading.BoundedSemaphore(2)
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=10)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode = WAL")
        self._db.execute("PRAGMA foreign_keys = ON")
        self._db.executescript(SCHEMA)
        # Checked for unknown addresses, so that the answer takes as long as for known ones
        self._decoy = self._hash_password(secrets.token_urlsafe(16))

    def close(self) -> None:
        """
        Closes the database.

        Returns:
            None
        """
        with self._lock:
            self._db.close()

    def _run(self, query: str, *values) -> sqlite3.Cursor:
        """
        Runs a query.

        Args:
            query (str): The SQL
            *values: What the question marks stand for

        Returns:
            cursor (sqlite3.Cursor): The result
        """
        with self._lock:
            return self._db.execute(query, values)

    def _get_one(self, query: str, *values) -> dict | None:
        """
        Gets the first row of a query.

        Args:
            query (str): The SQL
            *values: What the question marks stand for

        Returns:
            row (dict | None): The row, None if there is none
        """
        with self._lock:
            row = self._db.execute(query, values).fetchone()
        return dict(row) if row else None

    def _hash_password(self, password: str, salt: bytes | None = None) -> str:
        """
        Hashes a password.

        Args:
            password (str): The password
            salt (bytes | None): The salt, None for a new one

        Returns:
            stored (str): The salt and the hash
        """
        salt = salt or secrets.token_bytes(16)
        with self._hashing:
            digest = hashlib.scrypt(password.encode("utf-8", "replace"), salt=salt, **SCRYPT)
        return f"{salt.hex()}:{digest.hex()}"

    def _is_password(self, password: str, stored: str) -> bool:
        """
        Compares a password with a stored one.

        Args:
            password (str): The entered password
            stored (str): What _hash_password() returned

        Returns:
            is_correct (bool): Whether they are the same
        """
        salt = bytes.fromhex(stored.partition(":")[0])
        return hmac.compare_digest(self._hash_password(password, salt), stored)

    # Users

    def list_users(self) -> list[dict]:
        """
        Gets all users.

        Returns:
            users (list[dict]): The users without their passwords, oldest first
        """
        with self._lock:
            rows = self._db.execute(
                "SELECT id, email, created, seen, is_blocked FROM users ORDER BY created, id"
            ).fetchall()
        return [dict(row) for row in rows]

    def count_users(self) -> int:
        """
        Counts the users.

        Returns:
            count (int): The number of users
        """
        return self._get_one("SELECT count(*) AS count FROM users")["count"]

    def get_user(self, user_id: str) -> dict | None:
        """
        Gets a user.

        Args:
            user_id (str): The ID

        Returns:
            user (dict | None): The user, None if there is none with this ID
        """
        return self._get_one("SELECT id, email, created, seen, is_blocked FROM users WHERE id = ?", user_id)

    def find_user(self, email: str) -> dict | None:
        """
        Finds a user by the address.

        Args:
            email (str): A checked address

        Returns:
            user (dict | None): The user, None if nobody uses this mailbox
        """
        return self._get_one(
            "SELECT id, email, created, seen, is_blocked FROM users WHERE mailbox = ?", get_mailbox(email)
        )

    def set_blocked(self, user_id: str, is_blocked: bool) -> None:
        """
        Blocks a user or takes that back. Blocking also logs out.

        Args:
            user_id (str): The ID
            is_blocked (bool): Whether the user may no longer log in

        Returns:
            None
        """
        self._run("UPDATE users SET is_blocked = ? WHERE id = ?", int(is_blocked), user_id)
        if is_blocked:
            self._run("DELETE FROM sessions WHERE user_id = ?", user_id)

    def delete_user(self, user_id: str) -> None:
        """
        Removes a user from the database. What was used today stays until tomorrow, or
        deleting the account would reset the limits.

        Args:
            user_id (str): The ID

        Returns:
            None
        """
        user = self._get_one("SELECT mailbox FROM users WHERE id = ?", user_id)
        if user is None:
            return
        with self._lock:
            self._run("DELETE FROM links WHERE mailbox = ?", user["mailbox"])
            self._run("DELETE FROM sessions WHERE user_id = ?", user_id)
            self._run("DELETE FROM subscriptions WHERE user_id = ?", user_id)
            self._run("DELETE FROM periods WHERE user_id = ?", user_id)
            self._run("DELETE FROM notes WHERE name = ?", f"checkout {user_id}")
            self._run("DELETE FROM users WHERE id = ?", user_id)

    # Links in emails

    def create_link(self, email: str) -> str:
        """
        Creates the secret part of a link that lets somebody choose a password.

        Args:
            email (str): The address the link is sent to

        Returns:
            token (str): Only the owner of the mailbox may learn it
        """
        token = secrets.token_urlsafe(32)
        self._run(
            "INSERT INTO links (id, email, mailbox, expires) VALUES (?, ?, ?, ?)",
            _hash_token(token), email, get_mailbox(email), int(time.time()) + LINK_SECONDS,
        )
        return token

    def use_link(self, token: str, password: str, max_users: int) -> tuple[str, bool]:
        """
        Sets the password with a link, and creates the user with the first one. All other
        links and sessions of the user end.

        Args:
            token (str): The secret part of the link
            password (str): The new password
            max_users (int): How many users there may be

        Returns:
            user (tuple[str, bool]): The ID, and whether the user is new

        Raises:
            StoreError: If the link or the password cannot be used
        """
        check_password(password)
        stored = self._hash_password(password)
        now = int(time.time())

        with self._lock:
            link = self._get_one(
                "SELECT email, mailbox FROM links WHERE id = ? AND expires > ?", _hash_token(token), now
            )
            if link is None:
                raise StoreError("This link was used already or is too old. Ask for a new one.")

            user = self._get_one("SELECT id, is_blocked FROM users WHERE mailbox = ?", link["mailbox"])
            if user and user["is_blocked"]:
                raise StoreError("This account is blocked.")
            if user is None and self.count_users() >= max_users:
                raise StoreError("There is no room for new accounts right now.")

            if user:
                user_id = user["id"]
                self._run("UPDATE users SET password = ?, seen = ? WHERE id = ?", stored, now, user_id)
                self._run("DELETE FROM sessions WHERE user_id = ?", user_id)
            else:
                # The same mailbox gets the same ID again, see delete_user()
                digest = hashlib.sha256(link["mailbox"].encode()).hexdigest()
                user_id = digest[:32]
                self._run(
                    "INSERT INTO users (id, email, mailbox, password, created, seen) VALUES (?, ?, ?, ?, ?, ?)",
                    user_id, link["email"], link["mailbox"], stored, now, now,
                )
            self._run("DELETE FROM links WHERE mailbox = ?", link["mailbox"])
            return user_id, user is None

    # Sessions

    def check_login(self, email: str, password: str) -> str:
        """
        Checks an address and a password.

        Args:
            email (str): What was entered
            password (str): The password

        Returns:
            user_id (str): The ID of the user

        Raises:
            StoreError: If they do not belong together. It does not say which one is wrong.
        """
        mailbox = get_mailbox(email.strip().lower())
        user = self._get_one("SELECT id, password, is_blocked FROM users WHERE mailbox = ?", mailbox)
        is_correct = self._is_password(password[:MAX_PASSWORD_LENGTH + 1], user["password"] if user else self._decoy)
        if not user or not is_correct:
            raise StoreError("The email address or the password is not correct.")
        if user["is_blocked"]:
            raise StoreError("This account is blocked.")
        return user["id"]

    def create_session(self, user_id: str) -> str:
        """
        Logs a user in.

        Args:
            user_id (str): The ID of the user

        Returns:
            session_id (str): The value for the cookie
        """
        session_id = secrets.token_urlsafe(32)
        now = int(time.time())
        with self._lock:
            self._run("UPDATE users SET seen = ? WHERE id = ?", now, user_id)
            self._run("INSERT INTO sessions VALUES (?, ?, ?)", _hash_token(session_id), user_id, now + SESSION_SECONDS)
        return session_id

    def get_session_user(self, session_id: str) -> str | None:
        """
        Finds out who a session belongs to.

        Args:
            session_id (str): The value of the cookie

        Returns:
            user_id (str | None): The ID of the user, None if the session is not valid
        """
        if not session_id:
            return None
        row = self._get_one(
            "SELECT user_id FROM sessions WHERE id = ? AND expires > ?", _hash_token(session_id), int(time.time())
        )
        return row["user_id"] if row else None

    def end_session(self, session_id: str) -> None:
        """
        Logs out.

        Args:
            session_id (str): The value of the cookie

        Returns:
            None
        """
        self._run("DELETE FROM sessions WHERE id = ?", _hash_token(session_id))

    # Limits

    def count(self, user_id: str, kind: str, change: int = 1) -> None:
        """
        Remembers that something was used today.

        Args:
            user_id (str): The ID of the user
            kind (str): For example "short"
            change (int): How much to add, -1 to take one back

        Returns:
            None
        """
        self._run(
            "INSERT INTO usage VALUES (?, ?, ?, max(0, ?)) "
            "ON CONFLICT (user_id, day, kind) DO UPDATE SET count = max(0, count + ?)",
            user_id, _today(), kind, change, change,
        )

    def reserve(self, user_id: str, kind: str, limit: int, total: int) -> bool:
        """
        Counts something, but only if it is still allowed. One step, so that nothing can
        happen in between.

        Args:
            user_id (str): The ID of the user
            kind (str): For example "short"
            limit (int): How many one user may have per day, at least 1
            total (int): How many all users together may have per day

        Returns:
            is_reserved (bool): False if a limit is reached
        """
        day = _today()
        return self._run(
            "INSERT INTO usage SELECT ?, ?, ?, 1 "
            "WHERE (SELECT coalesce(sum(count), 0) FROM usage WHERE day = ? AND kind = ?) < ? "
            "ON CONFLICT (user_id, day, kind) DO UPDATE SET count = count + 1 WHERE count < ?",
            user_id, day, kind, day, kind, total, limit,
        ).rowcount == 1

    def get_count(self, user_id: str, kind: str) -> int:
        """
        Gets how much a user used today.

        Args:
            user_id (str): The ID of the user
            kind (str): For example "short"

        Returns:
            count (int): The number
        """
        row = self._get_one(
            "SELECT count FROM usage WHERE user_id = ? AND day = ? AND kind = ?", user_id, _today(), kind
        )
        return row["count"] if row else 0

    def get_total(self, kind: str) -> int:
        """
        Gets how much all users used today.

        Args:
            kind (str): For example "short"

        Returns:
            count (int): The number
        """
        row = self._get_one("SELECT sum(count) AS count FROM usage WHERE day = ? AND kind = ?", _today(), kind)
        return row["count"] or 0

    # Subscriptions, see hosted.billing

    def get_subscription(self, user_id: str) -> dict | None:
        """
        Gets what is known about the subscription of a user.

        Args:
            user_id (str): The ID of the user

        Returns:
            subscription (dict | None): The last one, None if there never was one
        """
        return self._get_one(
            "SELECT subscription, customer, status, starts, ends, is_ending FROM subscriptions WHERE user_id = ?", user_id
        )

    def save_subscription(
        self, user_id: str, subscription: str, customer: str, status: str, starts: int, ends: int, is_ending: bool
    ) -> None:
        """
        Replaces what is known about the subscription of a user.

        Args:
            user_id (str): The ID of the user
            subscription (str): The ID at Stripe
            customer (str): The ID of the customer at Stripe
            status (str): The status at Stripe
            starts (int): When the paid month started
            ends (int): When it ends
            is_ending (bool): Whether it is not renewed

        Returns:
            None
        """
        self._run(
            "INSERT OR REPLACE INTO subscriptions VALUES (?, ?, ?, ?, ?, ?, ?)",
            user_id, subscription, customer, status, starts, ends, int(is_ending),
        )

    def list_overdue(self, now: int, ended: tuple[str, ...]) -> list[str]:
        """
        Finds users whose paid month is over, without news about the next one.

        Args:
            now (int): The time
            ended (tuple[str, ...]): The statuses of subscriptions that do not go on

        Returns:
            user_ids (list[str]): The IDs of the users
        """
        with self._lock:
            rows = self._db.execute("SELECT user_id, status FROM subscriptions WHERE ends < ?", (now,)).fetchall()
        return [row["user_id"] for row in rows if row["status"] not in ended]

    def reserve_period(self, user_id: str, starts: int, limit: int) -> bool:
        """
        Counts a Short of a paid month, but only if there is one left.

        Args:
            user_id (str): The ID of the user
            starts (int): When the month started
            limit (int): How many there are, at least 1

        Returns:
            is_reserved (bool): False if all are used up
        """
        return self._run(
            "INSERT INTO periods VALUES (?, ?, 1) "
            "ON CONFLICT (user_id, starts) DO UPDATE SET count = count + 1 WHERE count < ?",
            user_id, starts, limit,
        ).rowcount == 1

    def release_period(self, user_id: str, starts: int) -> None:
        """
        Takes a Short of a paid month back.

        Args:
            user_id (str): The ID of the user
            starts (int): When the month started

        Returns:
            None
        """
        self._run("UPDATE periods SET count = max(0, count - 1) WHERE user_id = ? AND starts = ?", user_id, starts)

    def get_period_count(self, user_id: str, starts: int) -> int:
        """
        Gets how many Shorts a user made in a paid month.

        Args:
            user_id (str): The ID of the user
            starts (int): When the month started

        Returns:
            count (int): The number
        """
        row = self._get_one("SELECT count FROM periods WHERE user_id = ? AND starts = ?", user_id, starts)
        return row["count"] if row else 0

    def get_note(self, name: str) -> str:
        """
        Gets something the server remembers.

        Args:
            name (str): The name

        Returns:
            value (str): The value, empty if there is none
        """
        row = self._get_one("SELECT value FROM notes WHERE name = ?", name)
        return row["value"] if row else ""

    def set_note(self, name: str, value: str) -> None:
        """
        Remembers something.

        Args:
            name (str): The name
            value (str): The value, empty to forget it

        Returns:
            None
        """
        if value:
            self._run("INSERT OR REPLACE INTO notes VALUES (?, ?)", name, value)
        else:
            self._run("DELETE FROM notes WHERE name = ?", name)

    def tidy(self) -> None:
        """
        Removes what is too old to matter.

        Returns:
            None
        """
        now = int(time.time())
        with self._lock:
            self._run("DELETE FROM sessions WHERE expires <= ?", now)
            self._run("DELETE FROM links WHERE expires <= ?", now)
            self._run("DELETE FROM usage WHERE day < ?", _today())
