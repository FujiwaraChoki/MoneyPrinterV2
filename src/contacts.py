"""
Remembers who was contacted by the outreach and who does not want any emails.
"""
import json
import os
import re

from datetime import datetime
from typing import List

from cache import get_cache_path, locked, write_json

ADDRESS_PATTERN = re.compile(r"[^\s@<>,;\"]*@[^\s@<>,;\"]+\.[^\s@<>,;\"]+")


class ContactsError(RuntimeError):
    """
    Raised when the list of contacts cannot be used.
    """


def get_contacts_path() -> str:
    """
    Gets the path to the list of contacts.

    Returns:
        path (str): The path to the file
    """
    return os.path.join(get_cache_path(), "outreach.json")


def _read() -> dict:
    """
    Reads the list. The lock must be held. Unlike the other caches, a broken file is an
    error: starting with an empty one would write to people who opted out.

    Returns:
        content (dict): "contacted" and "opt_outs", each with a list of entries

    Raises:
        ContactsError: If the file cannot be used
    """
    path = get_contacts_path()
    content = {"contacted": [], "opt_outs": []}

    try:
        with open(path, encoding="utf-8") as file:
            stored = json.load(file)
        for key in content:
            content[key] = list(stored.get(key, []))
            for entry in content[key]:
                entry["email"].lower()
    except FileNotFoundError:
        return content
    except (OSError, ValueError, AttributeError, KeyError, TypeError) as e:
        raise ContactsError(
            f"The list of contacts and opt-outs {path} cannot be read: {e!r}. Repair it before "
            "you send any emails, otherwise people who opted out would be contacted again."
        ) from e

    return {**stored, **content}


def _clean_address(email: str) -> str:
    """
    Checks an address.

    Args:
        email (str): An email address, or "@domain.com" for everyone at a domain

    Returns:
        email (str): The address in lower case

    Raises:
        ValueError: If it is not an address
    """
    email = email.strip().lower()
    if not ADDRESS_PATTERN.fullmatch(email):
        raise ValueError(f"'{email}' is not an email address.")

    return email


def get_contacted() -> List[dict]:
    """
    Gets everyone who was contacted.

    Returns:
        contacted (List[dict]): "email", "company" and "date" of each
    """
    with locked(get_contacts_path()):
        return _read()["contacted"]


def get_opt_outs() -> List[dict]:
    """
    Gets everyone who does not want any emails.

    Returns:
        opt_outs (List[dict]): "email" and "date" of each
    """
    with locked(get_contacts_path()):
        return _read()["opt_outs"]


def get_block_reason(email: str) -> str:
    """
    Tells why an address must not be contacted.

    Args:
        email (str): The address

    Returns:
        reason (str): The reason, empty if it may be contacted
    """
    email = email.strip().lower()

    with locked(get_contacts_path()):
        content = _read()

    domain = email.rpartition("@")[2]
    for entry in content["opt_outs"]:
        blocked = entry["email"].strip().lower()
        # "@hotel.ch" also covers mail.hotel.ch
        if email == blocked or (
            blocked.startswith("@") and f".{domain}".endswith(f".{blocked[1:]}")
        ):
            return "opted out"

    if any(email == entry["email"].strip().lower() for entry in content["contacted"]):
        return "was already contacted"

    return ""


def add_contacted(email: str, company: str) -> None:
    """
    Remembers that an address was contacted.

    Args:
        email (str): The address
        company (str): The name of the business

    Returns:
        None
    """
    with locked(get_contacts_path()):
        content = _read()
        content["contacted"].append({
            "email": _clean_address(email),
            "company": company,
            "date": datetime.now().astimezone().isoformat(timespec="seconds"),
        })
        write_json(get_contacts_path(), content)


def remove_contacted(email: str) -> None:
    """
    Forgets a contact, because the server did not accept the email.

    Args:
        email (str): The address

    Returns:
        None
    """
    email = email.strip().lower()

    with locked(get_contacts_path()):
        content = _read()
        content["contacted"] = [
            entry for entry in content["contacted"] if entry["email"].strip().lower() != email
        ]
        write_json(get_contacts_path(), content)


def add_opt_out(email: str) -> bool:
    """
    Remembers that someone does not want any emails.

    Args:
        email (str): An address, or "@domain.com" for everyone at a domain

    Returns:
        added (bool): False if it was on the list already

    Raises:
        ValueError: If it is not an address
    """
    email = _clean_address(email)

    with locked(get_contacts_path()):
        content = _read()
        if any(entry["email"].strip().lower() == email for entry in content["opt_outs"]):
            return False

        content["opt_outs"].append({
            "email": email,
            "date": datetime.now().astimezone().isoformat(timespec="seconds"),
        })
        write_json(get_contacts_path(), content)

    return True
