"""
Runs and looks after the hosted version:

    python -m hosted serve               starts the server
    python -m hosted health              exit code 1 if the server does not answer
    python -m hosted users               lists the users
    python -m hosted block EMAIL         logs somebody out for good
    python -m hosted unblock EMAIL
    python -m hosted delete EMAIL        deletes a user with all files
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
    from hosted.limits import load_limits
    from hosted.mail import Mailer
    from hosted.server import serve

    serve(load_limits(), Mailer.from_environment(), host, port)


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
    from hosted.limits import load_limits
    from hosted.store import Store, StoreError, clean_email
    from hosted.workspace import Server, Workspaces

    limits = load_limits()
    store = Store(os.path.join(limits.data_dir, "users.db"))
    if command == "users":
        for user in store.list_users():
            days = [datetime.fromtimestamp(user[name], timezone.utc).strftime("%Y-%m-%d") for name in ("created", "seen")]
            made = store.get_count(user["id"], "short")
            print(f"{user['email']}  since {days[0]}  last login {days[1]}  Shorts today {made}"
                  f"{'  BLOCKED' if user['is_blocked'] else ''}")
        print(f"{store.count_users()} users, {store.get_total('short')} Shorts today")
        return

    user = store.find_user(clean_email(email))
    if user is None:
        raise StoreError(f"Nobody has an account with {email}.")
    if command == "delete":
        # The files of a job that still runs are removed by the server, see Workspaces.tidy()
        Workspaces(Server(limits, store)).delete(user["id"])
    else:
        store.set_blocked(user["id"], command == "block")
    print("Done.")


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
    for name in ("block", "unblock", "delete"):
        commands.add_parser(name, help=f"{name} a user").add_argument("email")
    options = parser.parse_args()

    try:
        if options.command == "serve":
            _run_server(options.host, options.port)
        elif options.command == "health":
            _check_health(options.port)
        else:
            _manage(options.command, getattr(options, "email", ""))
    except (RuntimeError, ValueError) as err:
        print(f"Error: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
