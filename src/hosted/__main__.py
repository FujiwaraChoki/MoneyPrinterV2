"""
Runs and looks after the hosted version:

    python -m hosted serve               starts the server
    python -m hosted health              exit code 1 if the server does not answer
    python -m hosted users               lists the users
    python -m hosted block EMAIL         logs somebody out for good
    python -m hosted unblock EMAIL
    python -m hosted delete EMAIL        deletes a user with all files
    python -m hosted test-storage        writes, reads and deletes a file in the storage
    python -m hosted test-mail EMAIL     sends an email
    python -m hosted test-billing        asks Stripe for the price
    python -m hosted test-services       writes a sentence and finds a photo with your keys
"""

import argparse
import os
import sys

from datetime import datetime, timezone


def _run_server(host: str, port: int) -> None:
    """
    Starts the server.

    Args:
        host (str): The address to listen on
        port (int): The port to listen on

    Returns:
        None
    """
    from hosted.billing import StripeSettings
    from hosted.limits import load_limits
    from hosted.mail import Mailer
    from hosted.server import serve
    from hosted.storage import Storage

    serve(load_limits(), Mailer.from_environment(), Storage.from_environment(), StripeSettings.from_environment(),
          host, port)


def _check_health(port: int) -> None:
    """
    Asks the server on this computer if it works.

    Args:
        port (int): The port it listens on

    Returns:
        None
    """
    import http.client

    from hosted.limits import load_limits

    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=8)
    try:
        # The server only answers to its own name
        connection.request("GET", "/api/health", headers={"Host": load_limits().host})
        status = connection.getresponse().status
    except OSError as err:
        raise RuntimeError(f"The server does not answer: {err}") from err
    finally:
        connection.close()
    if status != 200:
        raise RuntimeError(f"The server answers with an error ({status}).")


def _manage(command: str, email: str) -> None:
    """
    Shows or changes users.

    Args:
        command (str): "users", "block", "unblock" or "delete"
        email (str): The address of the user

    Returns:
        None
    """
    from hosted.billing import Billing, StripeSettings
    from hosted.limits import load_limits
    from hosted.storage import Storage
    from hosted.store import Store, StoreError, clean_email
    from hosted.workspace import Server, Workspaces

    limits = load_limits()
    store = Store(os.path.join(limits.data_dir, "users.db"))
    stripe = StripeSettings.from_environment()
    billing = Billing(stripe, limits, store) if stripe else None
    if command == "users":
        for user in store.list_users():
            days = [datetime.fromtimestamp(user[name], timezone.utc).strftime("%Y-%m-%d") for name in ("created", "seen")]
            made = store.get_count(user["id"], "short")
            pays = "  PAYS" if billing and billing.get_period(user["id"]) else ""
            print(f"{user['email']}  since {days[0]}  last login {days[1]}  Shorts today {made}{pays}"
                  f"{'  BLOCKED' if user['is_blocked'] else ''}")
        print(f"{store.count_users()} users, {store.get_total('short')} Shorts today")
        return

    user = store.find_user(clean_email(email))
    if user is None:
        raise StoreError(f"Nobody has an account with {email}.")
    if command == "delete":
        # The files of a job that still runs are removed by the server, see Workspaces.tidy()
        Workspaces(Server(limits, store, Storage.from_environment(), billing)).delete(user["id"])
    else:
        store.set_blocked(user["id"], command == "block")
        if command == "block" and billing:
            # Nobody pays for something they cannot use
            billing.end(user["id"])
    print("Done.")


def _test_storage() -> None:
    """
    Uses the storage like the server does.

    Returns:
        None
    """
    import tempfile

    import requests

    from hosted.storage import Storage, StorageError, get_key

    storage = Storage.from_environment()
    if storage is None:
        raise StorageError("There is no storage. Videos stay on the disk.")
    # Not the ID of a user, those are random
    user_id, content = "0" * 32, os.urandom(1000)
    key = get_key(user_id, "20000101-000000-000000")
    with tempfile.NamedTemporaryFile() as file:
        file.write(content)
        file.flush()
        storage.upload(file.name, key)
    try:
        response = requests.get(storage.create_link(key), headers={"Range": "bytes=0-9"}, timeout=20)
        if response.status_code != 206 or response.content != content[:10]:
            raise StorageError(f"The link to a file does not work ({response.status_code}).")
        if key not in storage.list_keys(f"shorts/{user_id}/"):
            raise StorageError("The file is missing in the list.")
    finally:
        storage.delete(key)
    if key in storage.list_keys(f"shorts/{user_id}/"):
        raise StorageError("The file was not deleted.")
    print("The storage works.")


def _test_billing() -> None:
    """
    Asks Stripe for the price.

    Returns:
        None
    """
    import tempfile

    from hosted.billing import Billing, BillingError, StripeSettings
    from hosted.limits import load_limits
    from hosted.store import Store

    stripe = StripeSettings.from_environment()
    if stripe is None:
        raise BillingError("There are no settings for Stripe. Everything is free.")
    with tempfile.TemporaryDirectory() as folder:
        store = Store(os.path.join(folder, "users.db"))
        price = Billing(stripe, load_limits(), store).load_price()
        store.close()
    mode = "test" if "_test_" in stripe.secret_key else "LIVE"
    print(f"Stripe works in {mode} mode: {price['text']} per {price['interval']} for {price['shorts']} Shorts.")


def _test_services() -> None:
    """
    Uses the services that the operator pays for like a Short does.

    Returns:
        None
    """
    import tempfile
    import time

    import config

    from hosted.limits import load_limits
    from image_provider import generate_image, get_image_credit
    from llm_provider import generate_json

    load_limits()
    if not config.get_included_services():
        raise RuntimeError("There are no keys for texts and images. Users bring their own.")
    schema = {
        "type": "object", "properties": {"sentence": {"type": "string"}},
        "required": ["sentence"], "additionalProperties": False,
    }
    with tempfile.TemporaryDirectory() as folder, config.use_data_dir(folder):
        with open(os.path.join(folder, "config.json"), "w", encoding="utf-8") as file:
            file.write("{}")
        os.mkdir(os.path.join(folder, ".mp"))
        start = time.monotonic()
        reply = generate_json("Write one short sentence about why cats purr.", schema)
        print(f"{config.get_openrouter_model()} wrote in {time.monotonic() - start:.1f} seconds: {reply['sentence']}")
        path = generate_image("a sleeping cat", os.path.join(folder, "photo.png"))
        print(f"Pexels has a photo: {get_image_credit(path)}")
    print("The services work.")


def _test_mail(email: str) -> None:
    """
    Sends an email like the server does.

    Args:
        email (str): The recipient

    Returns:
        None
    """
    from hosted.mail import Mailer
    from hosted.store import clean_email

    Mailer.from_environment().send(clean_email(email), "MoneyPrinter can send emails",
                                   "This is a test of the server. Nothing else to do.\n")
    print("The mail server took the email.")


def main() -> int:
    """
    Runs a command.

    Returns:
        exit_code (int): 1 if something went wrong
    """
    # Before anything of the app is loaded
    os.environ["MPV2_HOSTED"] = "1"

    parser = argparse.ArgumentParser(prog="python -m hosted", description="The hosted version of MoneyPrinterV2")
    commands = parser.add_subparsers(dest="command", required=True)
    server = commands.add_parser("serve", help="start the server")
    server.add_argument("--host", default="127.0.0.1")
    server.add_argument("--port", type=int, default=8765)
    health = commands.add_parser("health", help="check if the server answers")
    health.add_argument("--port", type=int, default=8765)
    commands.add_parser("users", help="list the users")
    commands.add_parser("test-storage", help="write, read and delete a file in the storage")
    commands.add_parser("test-billing", help="ask Stripe for the price")
    commands.add_parser("test-services", help="write a sentence and find a photo with your keys")
    commands.add_parser("test-mail", help="send an email").add_argument("email")
    for name in ("block", "unblock", "delete"):
        commands.add_parser(name, help=f"{name} a user").add_argument("email")
    options = parser.parse_args()

    try:
        if options.command == "serve":
            _run_server(options.host, options.port)
        elif options.command == "health":
            _check_health(options.port)
        elif options.command == "test-storage":
            _test_storage()
        elif options.command == "test-billing":
            _test_billing()
        elif options.command == "test-services":
            _test_services()
        elif options.command == "test-mail":
            _test_mail(options.email)
        else:
            _manage(options.command, getattr(options, "email", ""))
    except (RuntimeError, ValueError) as err:
        print(f"Error: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
