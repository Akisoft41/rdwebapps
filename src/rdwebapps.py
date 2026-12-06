#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Linux client for RemoteApps published through an RD Web feed.

See README.md, TODO.md and notes/ for details.

    rdwebapps login
    rdwebapps refresh
    rdwebapps launch <slug>
    rdwebapps list
    rdwebapps gui
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import NoReturn
from urllib.parse import urlsplit

APP_ID = "rdwebapps"
KEYRING_SERVICE = "rdwebapps"
FEED_PATH = "/RDWeb/Feed/webfeed.aspx"

CONFIG_HOME = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
CONFIG_PATH = CONFIG_HOME / APP_ID / "config.json"


def fail(message: str) -> NoReturn:
    raise SystemExit(f"{APP_ID}: {message}")


# --- Feed address -----------------------------------------------------------


def normalize_feed_url(value: str) -> str:
    """Turn a host or a feed address into the canonical feed URL.

    Accepts ``rds.example.com``, ``https://rds.example.com``,
    ``https://rds.example.com/RDWeb``, ``.../RDWeb/Feed`` and the full
    ``.../RDWeb/Feed/webfeed.aspx`` URL. HTTPS is required and credentials are
    rejected: they belong in the keyring, not in an address.
    """
    raw = value.strip()
    if not raw:
        fail("the feed URL is empty")
    if "://" not in raw:
        raw = f"https://{raw}"

    parts = urlsplit(raw)
    if parts.scheme.lower() != "https":
        fail("the feed URL must use https")
    if parts.username or parts.password:
        fail("do not put credentials in the feed URL; login asks for them")
    if not parts.hostname:
        fail(f"invalid feed URL: {value!r}")
    if parts.query or parts.fragment:
        fail("the feed URL cannot carry a query or a fragment")

    path = parts.path.rstrip("/")
    lower = path.lower()
    if path == "":
        path = FEED_PATH
    elif lower.endswith("/webfeed.aspx"):
        pass
    elif lower.endswith("/rdweb/feed"):
        path += "/webfeed.aspx"
    elif lower.endswith("/rdweb"):
        path += "/Feed/webfeed.aspx"
    else:
        fail("expected a host, a /RDWeb address or the full /RDWeb/Feed/webfeed.aspx URL")

    return f"https://{parts.netloc.lower()}{path}"


# --- Account ----------------------------------------------------------------


def split_account(value: str) -> tuple[str, str]:
    """Split ``DOMAIN\\user`` into (domain, user); keep other forms as user."""
    value = value.strip()
    if "\\" in value:
        domain, user = value.split("\\", 1)
        return domain.strip(), user.strip()
    return "", value


def account_name(domain: str, username: str) -> str:
    return f"{domain}\\{username}" if domain else username


# --- Keyring ----------------------------------------------------------------


def keyring_attributes(account: str, feed_url: str) -> list[str]:
    return ["service", KEYRING_SERVICE, "account", account, "feed", feed_url]


def secret_tool(*args: str, secret: str | None = None) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["secret-tool", *args],
            input=secret,
            text=True,
            capture_output=True,
            check=False,
        )
    except FileNotFoundError:
        fail("secret-tool is not installed (package libsecret-tools)")


def store_password(account: str, feed_url: str, password: str) -> None:
    label = f"{APP_ID}: {account} @ {feed_url}"
    result = secret_tool(
        "store",
        f"--label={label}",
        *keyring_attributes(account, feed_url),
        secret=password,
    )
    if result.returncode != 0:
        detail = result.stderr.strip() or f"exit code {result.returncode}"
        fail(f"cannot store the password in the keyring: {detail}")


def lookup_password(account: str, feed_url: str) -> str | None:
    result = secret_tool("lookup", *keyring_attributes(account, feed_url))
    if result.returncode != 0:
        return None
    return result.stdout.rstrip("\n")


# --- Configuration ----------------------------------------------------------


def load_config() -> dict[str, str]:
    try:
        text = CONFIG_PATH.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        fail(f"cannot read {CONFIG_PATH}: {exc}")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        fail(f"invalid JSON in {CONFIG_PATH}: {exc}")
    if not isinstance(data, dict):
        fail(f"invalid configuration in {CONFIG_PATH}: expected an object")
    return data


def save_config(config: dict[str, str]) -> None:
    directory = CONFIG_PATH.parent
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temp_name = tempfile.mkstemp(prefix=".config-", suffix=".json", dir=directory)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(config, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, CONFIG_PATH)
    except BaseException:
        Path(temp_name).unlink(missing_ok=True)
        raise


# --- login ------------------------------------------------------------------


def ask(prompt: str, default: str = "") -> str:
    if not sys.stdin.isatty():
        fail("no terminal for interactive input; pass the options on the command line")
    suffix = f" [{default}]" if default else ""
    answer = input(f"{prompt}{suffix}: ").strip()
    return answer or default


def read_password(from_stdin: bool) -> str:
    if from_stdin:
        password = sys.stdin.readline()
        if password == "":
            fail("no password on standard input")
        return password.rstrip("\n")
    if not sys.stdin.isatty():
        fail("no terminal to ask for the password; use --password-stdin")
    return getpass.getpass("Password: ")


def cmd_login(args: argparse.Namespace) -> None:
    config = load_config()

    feed = args.feed or ask("Feed URL or host", config.get("feed_url", ""))
    if not feed:
        fail("a feed URL is required")
    feed_url = normalize_feed_url(feed)

    previous = account_name(config.get("domain", ""), config.get("username", ""))
    account_input = args.user or ask(
        r"Account (DOMAIN\user or user@domain)", previous or os.environ.get("USER", "")
    )
    if not account_input:
        fail("an account is required")

    domain, username = split_account(account_input)
    if args.domain is not None:
        domain = args.domain.strip()
    elif not domain and "@" not in account_input:
        domain = ask("Domain (optional)", config.get("domain", "")).strip()
    if not username:
        fail("the account name is empty")
    account = account_name(domain, username)

    password = read_password(args.password_stdin)
    if not password:
        fail("the password is empty")

    store_password(account, feed_url, password)
    if lookup_password(account, feed_url) != password:
        fail("the keyring did not return the stored password")

    save_config({"feed_url": feed_url, "domain": domain, "username": username})
    print(f"Stored {account} for {feed_url} in the keyring ({KEYRING_SERVICE}).")


# --- Pending commands -------------------------------------------------------


def not_implemented(name: str) -> None:
    raise SystemExit(f"{name}: not implemented yet (see TODO.md)")


def cmd_refresh(_args: argparse.Namespace) -> None:
    not_implemented("refresh")


def cmd_launch(_args: argparse.Namespace) -> None:
    not_implemented("launch")


def cmd_list(_args: argparse.Namespace) -> None:
    not_implemented("list")


def cmd_gui(_args: argparse.Namespace) -> None:
    not_implemented("gui")


# --- Command line -----------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=APP_ID,
        description="RemoteApps from an RD Web feed.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    login = sub.add_parser("login", help="store the account and feed configuration")
    login.add_argument("--feed", help="feed URL or host, e.g. rds.example.com")
    login.add_argument("--user", help=r"account: DOMAIN\user, user@domain or bare user")
    login.add_argument("--domain", help="domain when the account is a bare user name")
    login.add_argument(
        "--password-stdin",
        action="store_true",
        help="read the password from standard input instead of the terminal",
    )
    login.set_defaults(func=cmd_login)

    refresh = sub.add_parser("refresh", help="update the application list")
    refresh.set_defaults(func=cmd_refresh)

    launch = sub.add_parser("launch", help="launch an application")
    launch.add_argument("slug")
    launch.set_defaults(func=cmd_launch)

    listing = sub.add_parser("list", help="list known applications")
    listing.set_defaults(func=cmd_list)

    gui = sub.add_parser("gui", help="open the management window")
    gui.set_defaults(func=cmd_gui)

    return parser


def main() -> None:
    args = build_parser().parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
