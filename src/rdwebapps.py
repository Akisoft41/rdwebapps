#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Linux client for RemoteApps published through an RD Web feed.

See README.md, TODO.md and notes/ for details.

    rdwebapps login
    rdwebapps change-password
    rdwebapps refresh
    rdwebapps launch <slug>
    rdwebapps list
    rdwebapps gui
"""
from __future__ import annotations

import argparse
import base64
import binascii
import fcntl
import getpass
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from dataclasses import dataclass
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NoReturn, TextIO
from urllib.parse import urljoin, urlsplit

APP_ID = "rdwebapps"
KEYRING_SERVICE = "rdwebapps"
FEED_PATH = "/RDWeb/Feed/webfeed.aspx"
PASSWORD_PAGE_PATH = "Pages/en-US/password.aspx"
PASSWORD_HTTP_TIMEOUT = 30
PASSWORD_MIN_LENGTH = 8
PASSWORD_MAX_LENGTH = 64
PASSWORD_DEFAULT_LENGTH = 20
PASSWORD_LOWERCASE = "abcdefghijklmnopqrstuvwxyz"
PASSWORD_UPPERCASE = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
PASSWORD_DIGITS = "0123456789"
# Printable ASCII without space, quotes, backslash or apostrophe: fewer
# keyboard-layout and remote-field mishaps.
PASSWORD_SYMBOLS = "!@#$%^&*()-_=+[]{};:,./?"
LAUNCHER_PREFIX = "rdwebapps-"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

CONFIG_HOME = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
DATA_HOME = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
CONFIG_PATH = CONFIG_HOME / APP_ID / "config.json"
DATA_DIR = DATA_HOME / APP_ID
ICONS_DIR = DATA_DIR / "icons"
APPLICATIONS_DIR = DATA_HOME / "applications"
MANIFEST_PATH = DATA_DIR / "manifest.json"
MENU_PATH = CONFIG_HOME / "menus" / "cinnamon-applications-merged" / f"{APP_ID}.menu"
DESKTOP_DIRECTORY_PATH = DATA_HOME / "desktop-directories" / f"{APP_ID}.directory"
WINDOW_STATE_PATH = CONFIG_HOME / APP_ID / "window.json"

CATEGORY_KEY = "RDWebApps"
CATEGORY_NETWORK = "Network"
CATEGORY_DEFAULT = "RemoteApps"

LAUNCH_LOG_NAME = "launch.log"
LAUNCH_LOG_MAX_BYTES = 1_000_000
PASSWORD_LOG_NAME = "password.log"


class AppError(Exception):
    """Expected failure, reported without a traceback."""


def fail(message: str) -> NoReturn:
    raise AppError(message)


def warn(message: str) -> None:
    print(f"{APP_ID}: warning: {message}", file=sys.stderr)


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


def keyring_attributes() -> list[str]:
    return ["service", KEYRING_SERVICE]


def legacy_keyring_attributes(account: str, feed_url: str) -> list[str]:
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


def store_password(password: str, account: str = "") -> None:
    """Store the password alone; everything else lives in config.json."""
    label = f"{APP_ID}: {account}" if account else APP_ID
    result = secret_tool(
        "store",
        f"--label={label}",
        *keyring_attributes(),
        secret=password,
    )
    if result.returncode != 0:
        detail = result.stderr.strip() or f"exit code {result.returncode}"
        fail(f"cannot store the password in the keyring: {detail}")


def lookup_password(account: str = "", feed_url: str = "") -> str | None:
    result = secret_tool("lookup", *keyring_attributes())
    if result.returncode != 0:
        return None
    secret = result.stdout.rstrip("\n")

    # Older versions also stored account and feed as attributes. Re-store the
    # secret with the single key so those attributes disappear.
    if account and feed_url:
        legacy = legacy_keyring_attributes(account, feed_url)
        if secret_tool("lookup", *legacy).returncode == 0:
            store_password(secret, account)
            secret_tool("clear", *legacy)
    return secret


# --- Password generator and server password change --------------------------


def generate_password(
    length: int,
    lowercase: bool,
    uppercase: bool,
    digits: bool,
    symbols: bool,
) -> str:
    """Random password with at least one character from each selected set."""
    if isinstance(length, bool) or not isinstance(length, int):
        fail("the password length must be an integer")
    if length < PASSWORD_MIN_LENGTH or length > PASSWORD_MAX_LENGTH:
        fail(
            f"the password length must be between {PASSWORD_MIN_LENGTH} "
            f"and {PASSWORD_MAX_LENGTH}"
        )
    options = [
        (lowercase, PASSWORD_LOWERCASE),
        (uppercase, PASSWORD_UPPERCASE),
        (digits, PASSWORD_DIGITS),
        (symbols, PASSWORD_SYMBOLS),
    ]
    for value, _chars in options:
        if not isinstance(value, bool):
            fail("each password category option must be true or false")
    selected = [chars for enabled, chars in options if enabled]
    if not selected:
        fail("select at least one character category")
    if length < len(selected):
        fail("the password length is too short for the selected categories")

    pool = "".join(selected)
    characters = [secrets.choice(chars) for chars in selected]
    characters.extend(
        secrets.choice(pool) for _ in range(length - len(characters))
    )
    secrets.SystemRandom().shuffle(characters)
    return "".join(characters)


def password_profile(password: str) -> str:
    """Describe a password without revealing any character."""
    lowercase = sum(1 for char in password if char in PASSWORD_LOWERCASE)
    uppercase = sum(1 for char in password if char in PASSWORD_UPPERCASE)
    digits = sum(1 for char in password if char in PASSWORD_DIGITS)
    symbols = len(password) - lowercase - uppercase - digits
    classes = sum(1 for count in (lowercase, uppercase, digits, symbols) if count)
    return (
        f"length={len(password)} classes={classes} "
        f"lowercase={lowercase} uppercase={uppercase} "
        f"digits={digits} symbols={symbols}"
    )


def open_log(name: str) -> TextIO | None:
    """Append handle for a data log, or None when it cannot be opened."""
    path = DATA_DIR / name
    try:
        if path.stat().st_size > LAUNCH_LOG_MAX_BYTES:
            path.replace(path.with_name(path.name + ".1"))
    except OSError:
        pass
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    except OSError:
        return None
    return os.fdopen(descriptor, "a", encoding="utf-8", errors="replace")


def append_password_log(message: str) -> None:
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
    except OSError:
        return
    log = open_log(PASSWORD_LOG_NAME)
    if log is None:
        return
    log.write(f"{log_stamp()} {message}\n")
    log.close()


def password_page_url(feed_url: str) -> str:
    """Password change page of the RD Web portal the feed belongs to."""
    parts = urlsplit(normalize_feed_url(feed_url))
    prefix = parts.path.rsplit("/", 2)[0]
    if not prefix.lower().endswith("/rdweb"):
        fail("the feed address has no standard RDWeb portal to change the password")
    return f"https://{parts.netloc}{prefix}/{PASSWORD_PAGE_PATH}"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def http_request(
    request: urllib.request.Request,
    timeout: int = PASSWORD_HTTP_TIMEOUT,
) -> tuple[int, str, bytes]:
    """Send one HTTPS request without following redirects.

    Returns the status, the Location header (or an empty string) and the body.
    """
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=timeout) as response:
            location = response.headers.get("Location", "")
            return response.status, str(location), response.read()
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read()
        except OSError:
            body = b""
        location = exc.headers.get("Location", "") if exc.headers else ""
        return exc.code, str(location), body
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        fail(f"cannot reach the password page: {reason}")


_PASSWORD_ROW_MESSAGES = {
    "tr2": "the new password is empty",
    "tr3": "the new passwords do not match",
    "tr4": "the server does not allow this account to change its password",
    "tr5": (
        "the new password does not meet the domain requirements "
        "(length, complexity, history or minimum password age)"
    ),
    "trErrorIncorrectCredentials": (
        "the server refused the account name or the current password"
    ),
}

_PASSWORD_QUERY_ERRORS = {
    "FailedLogon": (
        "the server refused the account name or the current password"
    ),
    "ComplexityFailed": (
        "the new password does not meet the domain requirements "
        "(length, complexity, history or minimum password age)"
    ),
    "FailedBlankPassword": "the new password is empty",
    "FailedPasswordMatch": "the new passwords do not match",
    "FailedGeneric": "the server refused the password change",
}


def visible_password_rows(html: str) -> set[str]:
    """Identifiers of table rows that the password page shows."""
    rows: set[str] = set()
    for match in re.finditer(r"<tr\b([^>]*)>", html, re.IGNORECASE):
        attributes = match.group(1)
        ident = re.search(r'\bid="([^"]+)"', attributes)
        if not ident:
            continue
        if re.search(r"display\s*:\s*none", attributes, re.IGNORECASE):
            continue
        rows.add(ident.group(1))
    return rows


def visible_password_row_details(html: str, rows: set[str]) -> str:
    """Visible row identifiers with their warning text, when present."""
    details = []
    for ident in sorted(rows):
        if not ident.startswith("tr"):
            continue
        match = re.search(
            rf'<tr[^>]*\bid="{re.escape(ident)}"[^>]*>.*?'
            r'<span[^>]*class="[^"]*wrng[^"]*"[^>]*>(.*?)</span>',
            html,
            re.IGNORECASE | re.DOTALL,
        )
        if match:
            text = " ".join(re.sub(r"<[^>]+>", " ", match.group(1)).split())
            details.append(f'{ident}="{text[:200]}"')
        else:
            details.append(ident)
    return ", ".join(details) or "none"


def interpret_password_page(status: int, body: bytes) -> None:
    """Accept the success marker, otherwise report the page's error."""
    if status != 200:
        append_password_log(f"password page answered HTTP {status}")
        fail(f"the password page answered HTTP {status}")
    html = decode_text(body)
    rows = visible_password_rows(html)
    append_password_log(
        f"password page rows: {visible_password_row_details(html, rows)}"
    )
    if "tr1" in rows:
        append_password_log("password change succeeded (visible success row)")
        return
    for ident, message in _PASSWORD_ROW_MESSAGES.items():
        if ident in rows:
            fail(message)
    fail("unexpected response from the password page; the password was not changed")


def change_password_on_server(
    feed_url: str,
    account: str,
    current_password: str,
    new_password: str,
) -> None:
    """Change the account password through the RD Web portal page.

    A single attempt is made: a failed logon counts towards the domain lockout
    policy and must not be retried automatically.
    """
    if not current_password:
        fail("the current password is empty")
    if not new_password:
        fail("the new password is empty")
    page_url = password_page_url(feed_url)
    append_password_log(
        f"change for {account} at {page_url}: new {password_profile(new_password)}, "
        f"same as current: {'yes' if new_password == current_password else 'no'}"
    )
    body = urllib.parse.urlencode(
        {
            "DomainUserName": account,
            "UserPass": current_password,
            "NewUserPass": new_password,
            "ConfirmNewUserPass": new_password,
        }
    ).encode("utf-8")
    request = urllib.request.Request(
        page_url,
        data=body,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    status, location, response_body = http_request(request)
    append_password_log(
        f"POST answered {status}"
        + (f" location={location}" if location else "")
        + f" body_length={len(response_body)}"
    )

    if status in {301, 302, 303, 307, 308}:
        if not location:
            append_password_log("password change failed: redirect without target")
            fail("the password page redirected without a target")
        target = urllib.parse.urljoin(page_url, location)
        parts = urlsplit(target)
        origin = urlsplit(page_url)
        if (
            parts.scheme.lower() != "https"
            or parts.netloc.lower() != origin.netloc.lower()
        ):
            append_password_log("password change failed: redirect to another host")
            fail("the password page redirected to another host; password unchanged")
        errors = urllib.parse.parse_qs(parts.query).get("Error")
        if errors:
            code = errors[0]
            if code == "PasswordSuccess":
                append_password_log("password change succeeded (Error=PasswordSuccess)")
                return
            append_password_log(f"password change failed: Error={code}")
            if code in _PASSWORD_QUERY_ERRORS:
                fail(_PASSWORD_QUERY_ERRORS[code])
            fail(f"the server refused the password change ({code})")
        status, location, response_body = http_request(
            urllib.request.Request(target, method="GET")
        )
        append_password_log(
            f"GET answered {status}"
            + (f" location={location}" if location else "")
            + f" body_length={len(response_body)}"
        )
        if status in {301, 302, 303, 307, 308}:
            append_password_log("password change failed: second redirect")
            fail("the password page redirected again; the password was not changed")

    interpret_password_page(status, response_body)


def change_account_password(new_password: str) -> str:
    """Change the configured account on the server, then store the new password.

    Returns the account name. The keyring is updated only once the server
    accepts the change, and read back to catch a broken keyring.
    """
    if not new_password:
        fail("the new password is empty")
    config = load_config()
    if not config.get("username"):
        fail("no account configured; run login first")
    if not config.get("feed_url"):
        fail("no feed configured; run login first")
    feed_url = normalize_feed_url(config["feed_url"])
    account = account_name(config.get("domain", ""), config["username"])
    current_password = lookup_password(account, feed_url)
    if current_password is None:
        fail("no password in the keyring for this account and feed; run login")
    change_password_on_server(
        feed_url, account, current_password, new_password
    )
    store_password(new_password, account)
    if lookup_password(account, feed_url) != new_password:
        append_password_log("password change failed: keyring read-back mismatch")
        fail("the keyring did not return the stored password")
    append_password_log(f"keyring updated for {account}")
    return account


# --- Files ------------------------------------------------------------------


def write_atomic(path: Path, data: bytes | str, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}-", dir=path.parent)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data.encode("utf-8") if isinstance(data, str) else data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    except BaseException:
        Path(temp_name).unlink(missing_ok=True)
        raise


def safe_unlink(path: Path, allowed_dir: Path) -> None:
    """Remove a generated file, never anything outside its directory."""
    if path.name in {"", ".", ".."}:
        return
    if path.parent.resolve() != allowed_dir.resolve():
        return
    path.unlink(missing_ok=True)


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
    text = json.dumps(config, indent=2, ensure_ascii=False) + "\n"
    write_atomic(CONFIG_PATH, text, 0o600)


def category_name(config: dict[str, str]) -> str:
    value = config.get("category")
    if value is None:
        return CATEGORY_DEFAULT
    return str(value).strip()


def category_token(config: dict[str, str]) -> str:
    return f"{CATEGORY_KEY};" if category_name(config) else f"{CATEGORY_NETWORK};"


def cups_command(*args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "LC_ALL": "C", "LANG": "C"}
    try:
        return subprocess.run(
            ["lpstat", *args],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
    except FileNotFoundError:
        return subprocess.CompletedProcess([], 1, "", "")


def default_printer() -> str | None:
    result = cups_command("-d")
    if result.returncode != 0:
        return None
    prefix = "system default destination:"
    line = result.stdout.strip()
    if line.lower().startswith(prefix):
        name = line[len(prefix) :].strip()
        return name or None
    return None


def printer_exists(name: str) -> bool:
    return cups_command("-p", name).returncode == 0


def cups_printers() -> list[str]:
    result = cups_command("-e")
    if result.returncode != 0:
        return []
    return sorted(line.strip() for line in result.stdout.splitlines() if line.strip())


def load_redirections(config: dict[str, str]) -> Redirections:
    section = config.get("redirections")
    if not isinstance(section, dict):
        section = {}

    clipboard = section.get("clipboard", True)
    if not isinstance(clipboard, bool):
        warn("redirections.clipboard must be true or false; using true")
        clipboard = True

    mode = section.get("printers", "none")
    if not isinstance(mode, str):
        warn("redirections.printers must be a string; using none")
        mode = "none"
    mode = mode.strip().lower()

    printer: str | None = None
    if mode == "all":
        printer = "/printer"
    elif mode == "default":
        name = default_printer()
        if name:
            printer = f"/printer:{name}"
    elif mode == "custom":
        name = str(section.get("printer_name", "")).strip()
        if not name:
            warn("redirections.printer_name is empty; no printer redirected")
        elif not re.fullmatch(r"[A-Za-z0-9._@-]+", name):
            warn(f"invalid printer name {name!r}; no printer redirected")
        elif not printer_exists(name):
            warn(f"printer {name!r} not found; no printer redirected")
        else:
            printer = f"/printer:{name}"
    elif mode != "none":
        warn(f"unknown redirections.printers value {mode!r}; using none")

    directory: Path | None = None
    raw_directory = section.get("directory")
    if raw_directory:
        path = Path(str(raw_directory)).expanduser()
        if not path.is_absolute():
            fail("redirections.directory must be an absolute path")
        if "," in str(path):
            fail("redirections.directory cannot contain a comma")
        if not path.is_dir():
            fail(f"redirections.directory does not exist: {path}")
        directory = path

    return Redirections(clipboard=clipboard, printer=printer, directory=directory)


def write_category_files(name: str) -> None:
    """Create the menu category, or remove it when the name is empty."""
    if not name:
        for path in (MENU_PATH, DESKTOP_DIRECTORY_PATH):
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                warn(f"cannot remove {path}: {exc}")
        return

    menu = (
        '<!DOCTYPE Menu PUBLIC "-//freedesktop//DTD Menu 1.0//EN"\n'
        ' "http://www.freedesktop.org/standards/menu-spec/menu-1.0.dtd">\n'
        "<Menu>\n"
        "  <Name>Applications</Name>\n"
        "  <Menu>\n"
        f"    <Name>{CATEGORY_KEY}</Name>\n"
        f"    <Directory>{DESKTOP_DIRECTORY_PATH.name}</Directory>\n"
        "    <Include>\n"
        f"      <Category>{CATEGORY_KEY}</Category>\n"
        "    </Include>\n"
        "  </Menu>\n"
        "</Menu>\n"
    )
    directory = (
        "[Desktop Entry]\n"
        "Type=Directory\n"
        f"Name={desktop_value(name)}\n"
        "Icon=rdwebapps\n"
    )
    write_atomic(MENU_PATH, menu, 0o644)
    write_atomic(DESKTOP_DIRECTORY_PATH, directory, 0o644)


# --- Feed retrieval ---------------------------------------------------------


def curl_escape(value: str) -> str:
    """Escape a value placed between double quotes in a curl config file."""
    return value.replace("\\", "\\\\").replace('"', '\\"')


def build_curl_config(
    feed_url: str,
    account: str,
    password: str,
    cookie: str | None = None,
    *,
    connect_timeout: int = 15,
    max_time: int = 60,
    retry: int = 3,
    retry_max_time: int = 120,
) -> str:
    lines = [
        f'url = "{curl_escape(feed_url)}"',
        f'user = "{curl_escape(f"{account}:{password}")}"',
        'header = "Accept: application/xml, text/xml;q=0.9, */*;q=0.1"',
    ]
    if cookie:
        lines.append(f'cookie = "{curl_escape(cookie)}"')
    lines += [
        "silent",
        "show-error",
        "location",
        "max-redirs = 5",
        'proto-redir = "=https"',
        "ntlm",
        "http1.1",
        f"connect-timeout = {connect_timeout}",
        f"max-time = {max_time}",
        f"retry = {retry}",
        "retry-delay = 2",
        "retry-connrefused",
        f"retry-max-time = {retry_max_time}",
        "",
    ]
    return "\n".join(lines)


# The feed is worth waiting for: it is one request and its failure is fatal.
FEED_REQUEST = {
    "connect_timeout": 15,
    "max_time": 60,
    "retry": 3,
    "retry_max_time": 120,
}
# A resource file is one of many and is recoverable: fail fast and move on.
RESOURCE_REQUEST = {
    "connect_timeout": 8,
    "max_time": 20,
    "retry": 1,
    "retry_max_time": 45,
}
RESOURCE_DOWNLOAD_WORKERS = 4


@dataclass
class RefreshResult:
    host: str
    applications: int
    icons: int
    removed: int
    skipped: int


@dataclass
class Redirections:
    clipboard: bool = True
    printer: str | None = None
    directory: Path | None = None


@dataclass
class FeedResponse:
    status: str
    content_type: str
    url: str
    body: bytes

    def describe(self) -> str:
        return (
            f"HTTP {self.status or '?'}, "
            f"{self.content_type or 'no content type'}, "
            f"{len(self.body)} bytes, {self.url or 'unknown URL'}"
        )


def preview(data: bytes, limit: int = 120) -> str:
    text = " ".join(data[:limit].decode("utf-8", errors="replace").split())
    if len(data) > limit:
        text += "..."
    return repr(text)


def is_feed_login(response: FeedResponse) -> bool:
    media_type = response.content_type.split(";", 1)[0].strip().lower()
    return media_type == "application/x-msts-webfeed-login"


def check_status(response: FeedResponse, feed_url: str) -> None:
    if response.status == "401":
        fail("the server rejected the credentials (HTTP 401); run login again")
    if response.status == "403":
        fail("the server denied access (HTTP 403)")
    if response.status != "200":
        fail(
            f"unexpected HTTP status: {response.status or 'none'} "
            f"from {response.url or feed_url}"
        )


def fetch_feed(feed_url: str, account: str, password: str) -> FeedResponse:
    return FeedSession(feed_url, account, password).load()


class FeedSession:
    """Feed requests sharing the same login cookie."""

    def __init__(self, feed_url: str, account: str, password: str) -> None:
        self.feed_url = feed_url
        self.account = account
        self.password = password
        self.cookie: str | None = None

    def get(self, url: str, **limits: int) -> FeedResponse:
        return curl_get(
            url, self.account, self.password, cookie=self.cookie, **limits
        )

    def load(self) -> FeedResponse:
        response = self.get(self.feed_url)
        check_status(response, self.feed_url)

        if is_feed_login(response):
            token = response.body.decode("utf-8", errors="replace").strip()
            if not token:
                fail("the feed login page returned an empty token")
            self.cookie = f".ASPXAUTH={token}"
            response = self.get(self.feed_url)
            check_status(response, self.feed_url)
            if is_feed_login(response):
                fail("the server refused the feed login token; login page returned again")

        return response

    def download(self, url: str) -> FeedResponse | None:
        try:
            response = self.get(url, **RESOURCE_REQUEST)
        except AppError as exc:
            warn(str(exc))
            return None
        if response.status != "200":
            warn(f"cannot download {url}: HTTP {response.status or 'none'}")
            return None
        return response


def resolve_resource_url(base_url: str, candidate: str) -> str | None:
    """Resolve a resource address, but only on the feed's own origin.

    The login cookie is a bearer token: sending it to another host would leak
    it, so absolute addresses elsewhere are refused.
    """
    if not candidate:
        return None
    absolute = urljoin(base_url, candidate)
    parts = urlsplit(absolute)
    base = urlsplit(base_url)
    if parts.scheme.lower() != "https":
        return None
    if parts.netloc.lower() != base.netloc.lower():
        return None
    return absolute


def decode_text(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    if data.startswith(b"\xef\xbb\xbf"):
        return data.decode("utf-8-sig")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def previous_resource_files(
    resource: dict[str, object],
    previous: dict[str, dict[str, object]],
) -> tuple[str | None, bytes | None]:
    """Last known good .rdp text and icon of a resource, when still on disk."""
    entry = previous.get(str(resource.get("id")))
    if not entry:
        return None, None

    rdp_text = None
    rdp_file = entry.get("rdp_file")
    if rdp_file:
        try:
            rdp_text = (DATA_DIR / str(rdp_file)).read_text(encoding="utf-8")
        except OSError:
            pass

    icon = None
    icon_file = entry.get("icon_file")
    if icon_file:
        try:
            icon = (DATA_DIR / str(icon_file)).read_bytes()
        except OSError:
            pass
    return rdp_text, icon


def materialize_resources(
    resources: list[dict[str, object]],
    feed_url: str,
    download,
    previous: dict[str, dict[str, object]] | None = None,
) -> list[dict[str, object]]:
    """Fetch the .rdp file and icon of resources that only provide addresses.

    Downloads run in a small pool. A resource whose files cannot be fetched
    keeps its previous .rdp and icon when they are still on disk, so a network
    hiccup does not remove its launcher.
    """
    previous = previous or {}

    def prepare(resource: dict[str, object]) -> dict[str, object] | None:
        old_rdp, old_icon = previous_resource_files(resource, previous)

        rdp = resource.get("rdp")
        if rdp is None:
            url = resolve_resource_url(feed_url, str(resource.get("rdp_url") or ""))
            if not url:
                warn(f"resource {resource['id']} has no usable RDP address; ignored")
                return None
            response = download(url)
            if response is None:
                if old_rdp is None:
                    warn(
                        f"resource {resource['id']} has no previous RDP file "
                        "to fall back to; ignored"
                    )
                    return None
                rdp = old_rdp
            else:
                rdp = decode_text(response.body)
                if not rdp.strip():
                    warn(f"resource {resource['id']} has an empty RDP file; ignored")
                    return None

        icon = resource.get("icon")
        if icon is None and resource.get("icon_url"):
            url = resolve_resource_url(feed_url, str(resource["icon_url"]))
            if url:
                response = download(url)
                if response is None:
                    icon = old_icon
                elif response.body.startswith(PNG_SIGNATURE):
                    icon = response.body
                else:
                    warn(f"the icon of {resource['title']!r} is not a PNG; ignored")

        resource["rdp"] = rdp
        resource["icon"] = icon
        return resource

    if not resources:
        return []

    workers = min(RESOURCE_DOWNLOAD_WORKERS, len(resources))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        ready = [
            prepared for prepared in pool.map(prepare, resources) if prepared
        ]
    return ready


def curl_get(
    feed_url: str,
    account: str,
    password: str,
    cookie: str | None = None,
    *,
    connect_timeout: int = 15,
    max_time: int = 60,
    retry: int = 3,
    retry_max_time: int = 120,
) -> FeedResponse:
    body_file = tempfile.NamedTemporaryFile(
        prefix="rdwebapps-feed-", suffix=".xml", delete=False
    )
    body_path = Path(body_file.name)
    body_file.close()
    try:
        try:
            result = subprocess.run(
                [
                    "curl",
                    "-K",
                    "-",
                    "--output",
                    str(body_path),
                    "--write-out",
                    "%{http_code}\t%{content_type}\t%{url_effective}",
                ],
                input=build_curl_config(
                    feed_url,
                    account,
                    password,
                    cookie,
                    connect_timeout=connect_timeout,
                    max_time=max_time,
                    retry=retry,
                    retry_max_time=retry_max_time,
                ),
                text=True,
                capture_output=True,
                check=False,
            )
        except FileNotFoundError:
            fail("curl is not installed")

        if result.returncode != 0:
            detail = " ".join(result.stderr.split()) or (
                f"curl exit code {result.returncode}"
            )
            fail(f"cannot reach {feed_url}: {detail}")

        meta = result.stdout.rstrip("\n").split("\t")
        status = meta[0] if meta else ""
        content_type = meta[1] if len(meta) > 1 else ""
        effective_url = meta[2] if len(meta) > 2 else ""

        try:
            body = body_path.read_bytes()
        except OSError as exc:
            fail(f"cannot read the feed response: {exc}")

        return FeedResponse(
            status=status,
            content_type=content_type,
            url=effective_url,
            body=body,
        )
    finally:
        body_path.unlink(missing_ok=True)


# --- Feed parsing -----------------------------------------------------------


def local_name(tag: str) -> str:
    """XML local name, without namespace."""
    return tag.rsplit("}", 1)[-1]


def child_text(element: ET.Element, name: str) -> str:
    for child in element:
        if local_name(child.tag) == name:
            return (child.text or "").strip()
    return ""


def strip_bom(data: bytes) -> bytes:
    return data[3:] if data.startswith(b"\xef\xbb\xbf") else data


def parse_feed(data: bytes, context: str = "") -> tuple[list[dict[str, object]], int]:
    """Return (RemoteApp resources, skipped non-RemoteApp resources)."""
    suffix = f" ({context})" if context else ""
    data = strip_bom(data)
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        fail(f"invalid feed XML: {exc}{suffix}; received {preview(data)}")

    root_name = local_name(root.tag).lower()
    if root_name == "html":
        fail(f"the server returned an HTML page instead of the feed{suffix}")
    if root_name not in {"workspace", "resourcecollection"}:
        fail(f"unexpected document <{root_name}>, not an RD Web feed{suffix}")

    resources: list[dict[str, object]] = []
    seen: set[str] = set()
    skipped = 0

    for element in root.iter():
        if local_name(element.tag) != "Resource":
            continue

        resource_type = element.get("Type", "")
        short_type = resource_type.rsplit(".", 1)[-1]
        if short_type and short_type != "RemoteApp":
            skipped += 1
            continue

        resource_id = (element.get("ID") or element.get("Id") or "").strip()
        if not resource_id:
            warn("a resource without ID was ignored")
            continue
        if resource_id in seen:
            warn(f"resource {resource_id} appears twice; keeping the first one")
            continue

        rdp = child_text(element, "RDPFileContents")
        rdp_url = None if rdp else find_resource_file_url(element)
        if not rdp and not rdp_url:
            warn(f"resource {resource_id} has no RDP content or address; ignored")
            continue

        title = (element.get("Title") or child_text(element, "Title") or resource_id).strip()
        icon_text = child_text(element, "IconContents")
        icon = decode_icon(icon_text, title) if icon_text else None
        icon_url = None if icon else find_icon_url(element)

        resources.append(
            {
                "id": resource_id,
                "title": title,
                "type": resource_type or "Microsoft.RemoteApp",
                "rdp": rdp or None,
                "rdp_url": rdp_url,
                "icon": icon,
                "icon_url": icon_url,
            }
        )
        seen.add(resource_id)

    return resources, skipped


def find_resource_file_url(element: ET.Element) -> str | None:
    for child in element.iter():
        if local_name(child.tag) == "ResourceFile":
            url = (child.get("URL") or "").strip()
            if url:
                return url
    return None


def find_icon_url(element: ET.Element) -> str | None:
    candidates: list[tuple[int, str]] = []
    for child in element.iter():
        name = local_name(child.tag)
        if name not in {"Icon32", "IconRaw"}:
            continue
        file_type = (child.get("FileType") or "").lower()
        url = (child.get("FileURL") or "").strip()
        if url and "png" in file_type:
            candidates.append((0 if name == "Icon32" else 1, url))
    return min(candidates)[1] if candidates else None


def decode_icon(value: str, title: str) -> bytes | None:
    if not value:
        return None
    compact = "".join(value.split())
    try:
        icon = base64.b64decode(compact, validate=True)
    except (binascii.Error, ValueError):
        warn(f"the icon of {title!r} is not valid base64; ignored")
        return None
    if not icon.startswith(PNG_SIGNATURE):
        warn(f"the icon of {title!r} is not a PNG; ignored")
        return None
    return icon


# --- Slugs ------------------------------------------------------------------


def slugify(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value)
    ascii_only = normalized.encode("ascii", "ignore").decode("ascii").lower()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_only).strip("-")
    return slug[:48].strip("-")


def valid_slug(value: str) -> bool:
    return bool(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", value))


def assign_slugs(
    resources: list[dict[str, object]], previous: dict[str, dict[str, object]]
) -> None:
    """Give every resource a unique slug, stable across refreshes."""
    used: set[str] = set()

    for resource in resources:
        old = previous.get(str(resource["id"]), {})
        slug = old.get("slug")
        if isinstance(slug, str) and valid_slug(slug) and slug not in used:
            resource["slug"] = slug
            used.add(slug)

    for resource in resources:
        if "slug" in resource:
            continue
        base = slugify(str(resource["title"])) or "app"
        slug = base
        counter = 2
        while slug in used:
            slug = f"{base}-{counter}"
            counter += 1
        resource["slug"] = slug
        used.add(slug)


# --- Generation -------------------------------------------------------------


def program_path() -> str:
    """Absolute path of the running program, for the launchers."""
    argv0 = sys.argv[0]
    if os.sep in argv0:
        return str(Path(argv0).resolve())
    found = shutil.which(argv0)
    return str(Path(found).resolve()) if found else argv0


def desktop_value(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )


def desktop_quote(value: str) -> str:
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("`", "\\`")
        .replace("$", "\\$")
    )
    return f'"{escaped}"'


def wm_class(slug: str) -> str:
    """WM_CLASS shared by the launcher and the FreeRDP window of one app."""
    return f"rdwebapps-{slug}"


def desktop_entry(
    resource: dict[str, object], feed_host: str, categories: str
) -> str:
    icon_line = ""
    if resource["icon_file"]:
        icon_line = f"Icon={DATA_DIR / str(resource['icon_file'])}\n"
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name={desktop_value(str(resource['title']))}\n"
        f"Comment=RemoteApp published by {desktop_value(feed_host)}\n"
        f"Exec={desktop_quote(program_path())} launch {resource['slug']}\n"
        f"{icon_line}"
        "Terminal=false\n"
        f"Categories={categories}\n"
        "StartupNotify=true\n"
        f"StartupWMClass={wm_class(str(resource['slug']))}\n"
        f"X-RDWebApps-ResourceId={desktop_value(str(resource['id']))}\n"
    )


def parse_manifest() -> tuple[dict[str, object], dict[str, dict[str, object]]]:
    try:
        text = MANIFEST_PATH.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}, {}
    except OSError as exc:
        warn(f"cannot read {MANIFEST_PATH}: {exc}; starting from scratch")
        return {}, {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        warn(f"invalid JSON in {MANIFEST_PATH}: {exc}; starting from scratch")
        return {}, {}
    if not isinstance(data, dict) or not isinstance(data.get("resources"), list):
        warn(f"unexpected manifest in {MANIFEST_PATH}; starting from scratch")
        return {}, {}

    previous: dict[str, dict[str, object]] = {}
    for item in data["resources"]:
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            previous[item["id"]] = item
    return data, previous


def purge_orphan_launchers(keep: set[str]) -> int:
    removed = 0
    try:
        entries = list(APPLICATIONS_DIR.glob(f"{LAUNCHER_PREFIX}*.desktop"))
    except OSError:
        return 0
    for path in entries:
        if path.name in keep:
            continue
        try:
            path.unlink()
            removed += 1
        except OSError as exc:
            warn(f"cannot remove {path}: {exc}")
    return removed


def desktop_directory() -> Path:
    """User Desktop folder, as configured in XDG user directories."""
    try:
        result = subprocess.run(
            ["xdg-user-dir", "DESKTOP"],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        return Path.home() / "Desktop"
    if result.returncode == 0:
        value = result.stdout.strip()
        if value:
            return Path(value)
    return Path.home() / "Desktop"


def trust_desktop_file(path: Path) -> None:
    """Mark a desktop launcher as trusted for Nemo/Cinnamon."""
    try:
        result = subprocess.run(
            ["gio", "set", str(path), "metadata::trusted", "true"],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        warn("gio is not installed; the desktop shortcut is not marked as trusted")
        return
    if result.returncode != 0:
        detail = " ".join(result.stderr.split()) or f"exit code {result.returncode}"
        warn(f"cannot mark the shortcut as trusted: {detail}")


def create_desktop_shortcut(slug: str) -> Path:
    """Copy the generated launcher of an application onto the desktop."""
    manifest, _ = parse_manifest()
    resources = {
        str(item["slug"])
        for item in manifest.get("resources", [])
        if isinstance(item, dict) and item.get("slug")
    }
    if slug not in resources:
        fail(f"unknown application {slug!r}; run refresh then list")
    launcher_name = f"{LAUNCHER_PREFIX}{slug}.desktop"
    launcher_path = APPLICATIONS_DIR / launcher_name
    try:
        content = launcher_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        fail(f"missing {launcher_path}; run refresh")
    except OSError as exc:
        fail(f"cannot read {launcher_path}: {exc}")
    desktop = desktop_directory()
    if not desktop.is_dir():
        fail(f"the desktop directory does not exist: {desktop}")
    target = desktop / launcher_name
    try:
        write_atomic(target, content, 0o755)
    except OSError as exc:
        fail(f"cannot create {target}: {exc}")
    trust_desktop_file(target)
    return target


# --- Launching --------------------------------------------------------------


def parse_rdp(text: str) -> dict[str, str]:
    """Parse the ``key:type:value`` lines of an .rdp file."""
    values: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(":", 2)
        if len(parts) != 3:
            continue
        key, _kind, value = parts
        values[key.strip().lower()] = value
    return values


def gateway_option_value(value: str) -> str:
    """Escape a gateway option value; commas split the option list."""
    return value.replace("\\", "\\\\").replace(",", "\\,").replace('"', '\\"')


def app_option_value(value: str) -> str:
    """FreeRDP splits ``/app:`` values on commas and rejects quoting them."""
    return value.replace("\r", " ").replace("\n", " ")


def build_launch_args(
    values: dict[str, str],
    domain: str,
    username: str,
    password: str,
    redirections: Redirections | None = None,
) -> list[str]:
    redirections = redirections or Redirections()
    host = values.get("full address") or values.get("alternate full address")
    if not host:
        fail("the .rdp file has no full address")

    port = values.get("server port", "").strip()
    if port and ":" not in host:
        host = f"{host}:{port}"

    args = [f"/v:{host}", f"/u:{account_name(domain, username)}", f"/p:{password}"]

    gateway = values.get("gatewayhostname", "").strip()
    if gateway:
        parts = [f"g:{gateway}"]
        if username:
            parts.append(f"u:{gateway_option_value(username)}")
        if domain:
            parts.append(f"d:{gateway_option_value(domain)}")
        if password:
            parts.append(f"p:{gateway_option_value(password)}")
        method = values.get("gatewayusagemethod", "").strip()
        if method.isdigit():
            # "Detect" (2) makes FreeRDP try the target locally first. The RD
            # Web feed names internal hosts that a Linux client cannot resolve,
            # and the fallback connection to the gateway then fails. The
            # gateway is the only usable path, so always use it.
            if method == "2":
                method = "1"
            parts.append(f"usage-method:{method}")
        args.append("/gateway:" + ",".join(parts))

    program = values.get("remoteapplicationprogram") or values.get("alternate shell")
    if program:
        app = [f"program:{app_option_value(program)}"]
        command = values.get("remoteapplicationcmdline", "")
        if command:
            app.append(f"cmd:{app_option_value(command)}")
        name = values.get("remoteapplicationname", "")
        if name:
            app.append(f"name:{app_option_value(name)}")
        args.append("/app:" + ",".join(app))
    elif values.get("remoteapplicationmode") == "1":
        fail("the .rdp file asks for RemoteApp mode but names no program")

    load_balance = values.get("loadbalanceinfo", "").strip()
    if load_balance:
        args.append(f"/load-balance-info:{load_balance}")

    args.append("+clipboard" if redirections.clipboard else "-clipboard")
    if redirections.printer:
        args.append(redirections.printer)
    if redirections.directory is not None:
        args.append(f"/drive:shared,{redirections.directory}")

    args.append("/cert:tofu")
    return args


def find_rdp_client() -> str:
    for name in ("xfreerdp3", "xfreerdp"):
        found = shutil.which(name)
        if found:
            return found
    fail("xfreerdp3 is not installed (package freerdp3-x11)")


def log_stamp() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def open_launch_log() -> TextIO | None:
    """Append handle for the launch log, or None when it cannot be opened."""
    path = DATA_DIR / LAUNCH_LOG_NAME
    try:
        if path.stat().st_size > LAUNCH_LOG_MAX_BYTES:
            path.replace(path.with_name(path.name + ".1"))
    except OSError:
        pass
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    except OSError:
        return None
    return os.fdopen(descriptor, "a", encoding="utf-8", errors="replace")


def append_launch_log(message: str) -> None:
    log = open_launch_log()
    if log is None:
        return
    log.write(f"{log_stamp()} {message}\n")
    log.close()


def reap_rdp_client(
    process: subprocess.Popen[str], slug: str, started: float, log: TextIO | None
) -> None:
    code = process.wait()
    if log is None:
        return
    elapsed = time.monotonic() - started
    log.write(f"{log_stamp()} launch {slug}: exit {code} after {elapsed:.1f}s\n")
    log.close()


def run_rdp_client(
    binary: str, args: list[str], slug: str
) -> subprocess.Popen[str]:
    log = open_launch_log()
    started = time.monotonic()
    offset = None
    if log is not None:
        log.seek(0, os.SEEK_END)
        offset = log.tell()
        log.write(f"{log_stamp()} launch {slug}: start\n")
        log.flush()

    try:
        process = subprocess.Popen(
            [binary, "/args-from:stdin"],
            stdin=subprocess.PIPE,
            text=True,
            start_new_session=True,
            stdout=log,
            stderr=log,
        )
    except OSError as exc:
        if log is not None:
            log.write(f"{log_stamp()} launch {slug}: cannot start {binary}: {exc}\n")
            log.close()
        fail(f"cannot start {binary}: {exc}")

    # Where this attempt begins in the log, so its output can be inspected
    # without being confused with another launch.
    process.log_path = str(DATA_DIR / LAUNCH_LOG_NAME) if log is not None else None
    process.log_offset = offset

    if process.stdin:
        process.stdin.write("\n".join(args) + "\n")
        process.stdin.close()
    # Reap the child when it exits, otherwise it stays a zombie while the GUI
    # process is alive.
    threading.Thread(
        target=reap_rdp_client,
        args=(process, slug, started, log),
        daemon=True,
    ).start()
    return process


# --- Commands ---------------------------------------------------------------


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


def store_login(feed_url: str, domain: str, username: str, password: str) -> None:
    account = account_name(domain, username)
    store_password(password, account)
    if lookup_password(account, feed_url) != password:
        fail("the keyring did not return the stored password")
    config = load_config()
    config.update({"feed_url": feed_url, "domain": domain, "username": username})
    save_config(config)


def read_new_password(from_stdin: bool) -> str:
    if from_stdin:
        password = sys.stdin.readline()
        if password == "":
            fail("no password on standard input")
        password = password.rstrip("\n")
        if not password:
            fail("the password is empty")
        return password
    if not sys.stdin.isatty():
        fail("no terminal to ask for the password; use --password-stdin")
    first = getpass.getpass("New password: ")
    if not first:
        fail("the password is empty")
    second = getpass.getpass("Confirm new password: ")
    if first != second:
        fail("the passwords do not match")
    return first


def save_account_config(
    feed: str,
    account_input: str,
    domain_input: str,
    password: str,
    redirections: dict[str, object] | None = None,
) -> None:
    """Validate and persist the configuration dialog fields."""
    if not account_input:
        fail("an account is required")
    feed_url = normalize_feed_url(feed)
    domain, username = split_account(account_input)
    if domain_input and not domain:
        domain = domain_input
    if not username:
        fail("the account name is empty")

    if password:
        store_login(feed_url, domain, username, password)
        if redirections is not None:
            config = load_config()
            config["redirections"] = redirections
            save_config(config)
        return

    config = load_config()
    account = account_name(domain, username)
    if lookup_password(account, feed_url) is None:
        fail(
            "no password is stored; enter the password to save the configuration"
        )

    config.update({"feed_url": feed_url, "domain": domain, "username": username})
    if redirections is not None:
        config["redirections"] = redirections
    save_config(config)


def load_window_state() -> dict[str, object]:
    try:
        data = json.loads(WINDOW_STATE_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def save_window_state(
    window: object,
    geometry: tuple[int, int, int, int] | None = None,
    view: str | None = None,
) -> None:
    state = load_window_state()
    maximized = bool(window.is_maximized())
    state["maximized"] = maximized
    if view is not None:
        state["view"] = view
    if not maximized:
        if geometry is None:
            width, height = window.get_size()
            x, y = window.get_position()
        else:
            x, y, width, height = geometry
        state.update({"width": width, "height": height, "x": x, "y": y})
    try:
        write_atomic(
            WINDOW_STATE_PATH,
            json.dumps(state, indent=2, ensure_ascii=False) + "\n",
            0o644,
        )
    except OSError as exc:
        warn(f"cannot save the window state: {exc}")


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

    password = read_password(args.password_stdin)
    if not password:
        fail("the password is empty")

    store_login(feed_url, domain, username, password)
    print(
        f"Stored {account_name(domain, username)} for {feed_url} "
        f"in the keyring ({KEYRING_SERVICE})."
    )


def cmd_change_password(args: argparse.Namespace) -> None:
    new_password = read_new_password(args.password_stdin)
    account = change_account_password(new_password)
    print(
        f"Changed the password for {account} and stored it "
        f"in the keyring ({KEYRING_SERVICE})."
    )


def refresh() -> RefreshResult:
    config = load_config()
    if not config.get("username"):
        fail("no account configured; run login first")
    if not config.get("feed_url"):
        fail("no feed configured; run login first")

    feed_url = normalize_feed_url(config["feed_url"])
    account = account_name(config.get("domain", ""), config["username"])
    password = lookup_password(account, feed_url)
    if password is None:
        fail("no password in the keyring for this account and feed; run login")

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    lock = open(DATA_DIR / ".refresh.lock", "a+", encoding="utf-8")
    try:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            fail("another refresh is already running")

        session = FeedSession(feed_url, account, password)
        response = session.load()
        data = strip_bom(response.body)
        if not data.lstrip().startswith(b"<"):
            fail(
                "the server returned something that is not XML "
                f"({response.describe()}): {preview(data)}"
            )
        resources, skipped = parse_feed(data, response.describe())
        if not resources:
            fail("the feed contains no RemoteApp; nothing changed")
        _, previous = parse_manifest()
        resources = materialize_resources(
            resources, feed_url, session.download, previous
        )
        if not resources:
            fail("no RemoteApp could be read from the feed; nothing changed")

        categories = category_token(config)
        write_category_files(category_name(config))

        assign_slugs(resources, previous)

        host = urlsplit(feed_url).hostname or feed_url
        new_ids: set[str] = set()
        icons = 0
        for resource in resources:
            slug = str(resource["slug"])
            resource["rdp_file"] = f"{slug}.rdp"
            resource["icon_file"] = f"icons/{slug}.png" if resource["icon"] else None
            resource["desktop_file"] = f"{LAUNCHER_PREFIX}{slug}.desktop"

            old = previous.get(str(resource["id"]), {})
            if old.get("icon_file") and not resource["icon_file"]:
                safe_unlink(DATA_DIR / str(old["icon_file"]), ICONS_DIR)

            rdp_text = str(resource["rdp"])
            if not rdp_text.endswith("\n"):
                rdp_text += "\n"
            write_atomic(DATA_DIR / str(resource["rdp_file"]), rdp_text, 0o644)

            if resource["icon"]:
                write_atomic(DATA_DIR / str(resource["icon_file"]), resource["icon"], 0o644)
                icons += 1

            write_atomic(
                APPLICATIONS_DIR / str(resource["desktop_file"]),
                desktop_entry(resource, host, categories),
                0o644,
            )
            new_ids.add(str(resource["id"]))

        removed = 0
        for resource_id, old in previous.items():
            if resource_id in new_ids:
                continue
            safe_unlink(DATA_DIR / str(old.get("rdp_file", "")), DATA_DIR)
            safe_unlink(DATA_DIR / str(old.get("icon_file", "")), ICONS_DIR)
            safe_unlink(
                APPLICATIONS_DIR / str(old.get("desktop_file", "")), APPLICATIONS_DIR
            )
            removed += 1
        removed += purge_orphan_launchers(
            {str(resource["desktop_file"]) for resource in resources}
        )

        manifest = {
            "feed_url": feed_url,
            "refreshed": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "resources": [
                {
                    "id": resource["id"],
                    "slug": resource["slug"],
                    "title": resource["title"],
                    "type": resource["type"],
                    "rdp_file": resource["rdp_file"],
                    "icon_file": resource["icon_file"],
                    "desktop_file": resource["desktop_file"],
                }
                for resource in resources
            ],
        }
        write_atomic(
            MANIFEST_PATH,
            json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
            0o644,
        )
    finally:
        lock.close()

    return RefreshResult(
        host=host,
        applications=len(resources),
        icons=icons,
        removed=removed,
        skipped=skipped,
    )


def cmd_refresh(_args: argparse.Namespace) -> None:
    result = refresh()
    print(
        f"Refreshed {result.applications} "
        f"{'application' if result.applications == 1 else 'applications'} "
        f"from {result.host}: {result.icons} "
        f"{'icon' if result.icons == 1 else 'icons'}, {result.removed} removed."
    )
    if result.skipped == 1:
        print(
            "Skipped 1 published resource that is not a RemoteApp "
            "(full desktops are not supported yet)."
        )
    elif result.skipped:
        print(
            f"Skipped {result.skipped} published resources that are not RemoteApps "
            "(full desktops are not supported yet)."
        )


def cmd_list(_args: argparse.Namespace) -> None:
    manifest, _ = parse_manifest()
    resources = [
        item
        for item in manifest.get("resources", [])
        if isinstance(item, dict) and item.get("slug") and item.get("title")
    ]
    if not resources:
        fail("no applications known; run refresh first")

    width = max(len(str(item["slug"])) for item in resources)
    for item in sorted(resources, key=lambda entry: str(entry["slug"])):
        print(f"{item['slug']!s:<{width}}  {item['title']}")


def launch(slug: str) -> subprocess.Popen[str]:
    append_launch_log(f"launch {slug}: requested")
    manifest, _ = parse_manifest()
    resources = {
        str(item["slug"]): item
        for item in manifest.get("resources", [])
        if isinstance(item, dict) and item.get("slug")
    }
    resource = resources.get(slug)
    if resource is None:
        fail(f"unknown application {slug!r}; run refresh then list")

    rdp_path = DATA_DIR / str(resource.get("rdp_file", ""))
    try:
        text = rdp_path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        fail(f"missing {rdp_path}; run refresh")
    except OSError as exc:
        fail(f"cannot read {rdp_path}: {exc}")

    config = load_config()
    if not config.get("username"):
        fail("no account configured; run login first")
    feed_url = normalize_feed_url(config.get("feed_url", ""))
    account = account_name(config.get("domain", ""), config["username"])
    password = lookup_password(account, feed_url)
    if password is None:
        fail("no password in the keyring for this account and feed; run login")

    if not os.environ.get("DISPLAY"):
        fail("no X display available; launch needs a graphical session")

    values = parse_rdp(text)
    redirections = load_redirections(config)
    rdp_args = build_launch_args(
        values,
        config.get("domain", ""),
        config["username"],
        password,
        redirections,
    )
    # The window carries the launcher's class: the shell then associates it
    # with the .desktop file and shows the launcher icon in the taskbar, not
    # the icon the server sends over RAIL.
    rdp_args.append(f"/wm-class:{wm_class(slug)}")
    return run_rdp_client(find_rdp_client(), rdp_args, slug)


def cmd_launch(args: argparse.Namespace) -> None:
    launch(args.slug)


def display_path(path: Path) -> str:
    try:
        return "~/" + str(path.relative_to(Path.home()))
    except ValueError:
        return str(path)


def application_details(resource: dict[str, object]) -> list[tuple[str, str]]:
    """Label/value pairs shown for one application."""
    rows: list[tuple[str, str]] = [
        ("Title", str(resource.get("title") or "")),
        ("Slug", str(resource.get("slug") or "")),
        ("Resource ID", str(resource.get("id") or "")),
        ("Type", str(resource.get("type") or "")),
    ]
    for label, base, key in (
        ("RDP file", DATA_DIR, "rdp_file"),
        ("Icon", DATA_DIR, "icon_file"),
        ("Launcher", APPLICATIONS_DIR, "desktop_file"),
    ):
        value = resource.get(key)
        if value:
            rows.append((label, display_path(base / str(value))))

    rdp_file = resource.get("rdp_file")
    if rdp_file:
        try:
            values = parse_rdp(
                (DATA_DIR / str(rdp_file)).read_text(encoding="utf-8-sig")
            )
        except OSError:
            values = {}
        address = values.get("full address") or values.get("alternate full address")
        port = values.get("server port", "").strip()
        if address and port and ":" not in address:
            address = f"{address}:{port}"
        for label, value in (
            ("Full address", address),
            ("Gateway", values.get("gatewayhostname")),
            ("Program", values.get("remoteapplicationprogram")
             or values.get("alternate shell")),
            ("Command line", values.get("remoteapplicationcmdline")),
            ("Load balance", values.get("loadbalanceinfo")),
        ):
            if value:
                rows.append((label, str(value).strip()))
    return rows


def read_attempt_output(process) -> str:
    """The log segment written by one client attempt."""
    offset = getattr(process, "log_offset", None)
    path = getattr(process, "log_path", None)
    if offset is None or path is None:
        return ""
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            handle.seek(offset)
            return handle.read()
    except OSError:
        return ""


def exit_outcome(process, code: int) -> str:
    """Classify a finished client: "closed", "connection" or "failed".

    "closed" is a session that ended normally — the application was closed or
    the server logged the session off. "connection" is the client never
    reached the server. Anything else is an unexplained failure.
    """
    if code == 0:
        return "closed"
    output = read_attempt_output(process)
    if "Failed to connect" in output:
        return "connection"
    if "ERRINFO_LOGOFF_BY_USER" in output:
        return "closed"
    if "ERRINFO_RPC_INITIATED_DISCONNECT" in output:
        return "closed"
    return "failed"


def run_gui() -> None:
    """GTK3 management window; imported lazily to keep the core headless."""
    try:
        import gi

        gi.require_version("Gtk", "3.0")
        from gi.repository import Gdk, GLib, Gtk, Pango
    except (ImportError, ValueError) as exc:
        fail(f"GTK3/PyGObject is not available: {exc}")

    if not os.environ.get("DISPLAY"):
        fail("no X display available; gui needs a graphical session")

    # How long the spinner and the status line stay for one attempt, and how
    # long the window waits before retrying a failed connection.
    LAUNCH_INDICATION_MS = 15_000
    LAUNCH_RETRY_DELAY_MS = 30_000

    def install_css() -> None:
        """Semi-transparent backing behind the launch spinner."""
        provider = Gtk.CssProvider()
        try:
            provider.load_from_data(
                b".launch-overlay { background-color: rgba(0, 0, 0, 0.55);"
                b" border-radius: 6px; }"
                b".app-tile { border-radius: 4px;"
                b" transition: background-color 150ms ease; }"
                b".app-tile:hover { background-color: alpha(@theme_fg_color, 0.05); }"
                b".app-tile:selected:hover {"
                b" background-color: mix(@theme_selected_bg_color, #000000, 0.1); }"
            )
        except GLib.Error:
            return
        screen = Gdk.Screen.get_default()
        if screen is not None:
            Gtk.StyleContext.add_provider_for_screen(
                screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

    def refresh_time_text(value: object) -> str:
        if not isinstance(value, str) or not value:
            return "Never refreshed"
        try:
            stamp = datetime.fromisoformat(value).astimezone()
        except ValueError:
            return f"Last refresh: {value}"
        return "Last refresh: " + stamp.strftime("%Y-%m-%d %H:%M")

    def position_is_visible(x: int, y: int, width: int, height: int) -> bool:
        display = Gdk.Display.get_default()
        if display is None:
            return False
        for index in range(display.get_n_monitors()):
            area = display.get_monitor(index).get_geometry()
            if (
                x < area.x + area.width
                and x + width > area.x
                and y < area.y + area.height
                and y + height > area.y
            ):
                return True
        return False

    class ApplicationIcon(Gtk.Overlay):
        """Application icon with a transient spinner while the session starts."""

        def __init__(
            self, resource: dict[str, object], size: int, spinner_size: int
        ) -> None:
            super().__init__()
            self.slug = str(resource["slug"])

            image = Gtk.Image()
            icon_file = resource.get("icon_file")
            icon_path = DATA_DIR / str(icon_file) if icon_file else None
            if icon_path is not None and icon_path.is_file():
                image.set_from_file(str(icon_path))
            else:
                image.set_from_icon_name("applications-internet", Gtk.IconSize.DND)
            image.set_pixel_size(size)
            self.add(image)

            self.overlay = Gtk.Box()
            self.overlay.get_style_context().add_class("launch-overlay")
            self.overlay.set_halign(Gtk.Align.CENTER)
            self.overlay.set_valign(Gtk.Align.CENTER)
            self.overlay.set_border_width(3)
            self.overlay.set_no_show_all(True)
            self.spinner = Gtk.Spinner()
            self.spinner.set_size_request(spinner_size, spinner_size)
            self.overlay.pack_start(self.spinner, True, True, 0)
            self.add_overlay(self.overlay)

        def set_busy(self, busy: bool) -> None:
            if busy:
                # no_show_all keeps the overlay hidden at build time; clear it
                # so show_all() reaches the spinner, then restore it.
                self.overlay.set_no_show_all(False)
                self.overlay.show_all()
                self.overlay.set_no_show_all(True)
                self.spinner.start()
            else:
                self.spinner.stop()
                self.overlay.hide()

    class ApplicationRow(Gtk.ListBoxRow):
        def __init__(self, resource: dict[str, object]) -> None:
            super().__init__()
            self.slug = str(resource["slug"])

            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            box.set_border_width(8)

            self.icon = ApplicationIcon(resource, 32, 20)
            box.pack_start(self.icon, False, False, 0)

            labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            labels.set_valign(Gtk.Align.CENTER)
            title = Gtk.Label(xalign=0)
            title.set_ellipsize(Pango.EllipsizeMode.END)
            title.set_max_width_chars(20)
            title.set_markup(
                f"<b>{GLib.markup_escape_text(str(resource.get('title', self.slug)))}</b>"
            )
            slug = Gtk.Label(xalign=0, label=self.slug)
            slug.set_ellipsize(Pango.EllipsizeMode.END)
            slug.set_max_width_chars(20)
            slug.get_style_context().add_class("dim-label")
            labels.pack_start(title, False, False, 0)
            labels.pack_start(slug, False, False, 0)
            box.pack_start(labels, True, True, 0)

            self.add(box)


    class ApplicationCard(Gtk.Box):
        def __init__(self, resource: dict[str, object]) -> None:
            super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            self.slug = str(resource["slug"])
            self.set_size_request(210, -1)
            self.set_valign(Gtk.Align.START)
            self.set_border_width(6)

            self.icon = ApplicationIcon(resource, 24, 16)
            self.pack_start(self.icon, False, False, 0)

            labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            labels.set_valign(Gtk.Align.CENTER)
            title = Gtk.Label(xalign=0)
            title.set_ellipsize(Pango.EllipsizeMode.END)
            title.set_max_width_chars(20)
            title.set_markup(
                f"<b>{GLib.markup_escape_text(str(resource.get('title', self.slug)))}</b>"
            )
            slug = Gtk.Label(xalign=0, label=self.slug)
            slug.set_ellipsize(Pango.EllipsizeMode.END)
            slug.set_max_width_chars(20)
            slug.get_style_context().add_class("dim-label")
            labels.pack_start(title, False, False, 0)
            labels.pack_start(slug, False, False, 0)
            self.pack_start(labels, True, True, 0)

    class ApplicationCell(Gtk.Box):
        """Large icon with a title below, for the grid view."""

        def __init__(self, resource: dict[str, object]) -> None:
            super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            self.slug = str(resource["slug"])
            self.set_size_request(112, -1)
            self.set_border_width(6)

            self.icon = ApplicationIcon(resource, 48, 28)
            self.icon.set_halign(Gtk.Align.CENTER)
            self.pack_start(self.icon, False, False, 0)

            title = Gtk.Label(xalign=0.5, justify=Gtk.Justification.CENTER)
            title.set_ellipsize(Pango.EllipsizeMode.END)
            title.set_max_width_chars(14)
            title.set_label(str(resource.get("title") or self.slug))
            self.pack_start(title, False, False, 0)

    class ManagementWindow(Gtk.Window):
        def __init__(self) -> None:
            super().__init__(title="RemoteApps")
            self.set_default_size(640, 560)
            theme = Gtk.IconTheme.get_default()
            self.set_icon_name(
                "rdwebapps"
                if theme.has_icon("rdwebapps")
                else "applications-internet"
            )
            self.view_mode = "list"
            self.icons: dict[str, list[ApplicationIcon]] = {}
            self.launches: dict[str, dict[str, object]] = {}
            self.launch_serial = 0
            self.hovered: dict[Gtk.FlowBox, object] = {}
            self.titles: dict[str, str] = {}
            self.resources: dict[str, dict[str, object]] = {}
            self.menu = None
            self.default_status = "Never refreshed"
            self.destroyed = False
            self.refreshing = False

            outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            self.add(outer)

            toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            toolbar.set_border_width(8)
            outer.pack_start(toolbar, False, False, 0)

            self.refresh_button = Gtk.Button(label="Refresh")
            self.refresh_button.set_image(
                Gtk.Image.new_from_icon_name("view-refresh", Gtk.IconSize.BUTTON)
            )
            self.refresh_button.set_always_show_image(True)
            self.refresh_button.connect("clicked", self.on_refresh)
            toolbar.pack_start(self.refresh_button, False, False, 0)

            self.account_button = Gtk.Button(label="Config…")
            self.account_button.connect("clicked", self.on_account)
            toolbar.pack_start(self.account_button, False, False, 0)

            self.view_label = Gtk.Label(label="View")
            self.view_label.get_style_context().add_class("dim-label")
            self.view_combo = Gtk.ComboBoxText()
            for value, label in (
                ("list", "List"),
                ("grid", "Grid"),
                ("columns", "Columns"),
            ):
                self.view_combo.append(value, label)
            self.view_combo.set_tooltip_text("Application view")
            self.view_combo.connect("changed", self.on_view_changed)

            self.count_label = Gtk.Label(xalign=1)
            self.count_label.get_style_context().add_class("dim-label")
            toolbar.pack_end(self.count_label, True, True, 0)
            toolbar.pack_end(self.view_combo, False, False, 0)
            toolbar.pack_end(self.view_label, False, False, 0)

            self.info_bar = Gtk.InfoBar()
            self.info_bar.set_no_show_all(True)
            self.info_bar.set_show_close_button(True)
            self.info_label = Gtk.Label(xalign=0, wrap=True)
            self.info_bar.get_content_area().add(self.info_label)
            self.info_bar.connect("response", lambda bar, _response: bar.hide())
            outer.pack_start(self.info_bar, False, False, 0)

            scrolled = Gtk.ScrolledWindow()
            scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            outer.pack_start(scrolled, True, True, 0)

            self.listbox = Gtk.ListBox()
            self.listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
            self.listbox.set_activate_on_single_click(False)
            self.listbox.connect("row-activated", self.on_row_activated)
            self.listbox.connect("button-press-event", self.on_list_button)

            self.gridbox = Gtk.FlowBox()
            self.gridbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
            self.gridbox.set_activate_on_single_click(False)
            self.gridbox.set_homogeneous(True)
            self.gridbox.set_valign(Gtk.Align.START)
            self.gridbox.set_column_spacing(6)
            self.gridbox.set_row_spacing(6)
            self.gridbox.set_margin_start(8)
            self.gridbox.set_margin_end(8)
            self.gridbox.set_margin_top(8)
            self.gridbox.set_margin_bottom(8)
            self.gridbox.connect("child-activated", self.on_grid_activated)

            self.flowbox = Gtk.FlowBox()
            self.flowbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
            self.flowbox.set_activate_on_single_click(False)
            self.flowbox.set_homogeneous(False)
            self.flowbox.set_valign(Gtk.Align.START)
            self.flowbox.set_column_spacing(6)
            self.flowbox.set_row_spacing(6)
            self.flowbox.set_margin_start(8)
            self.flowbox.set_margin_end(8)
            self.flowbox.set_margin_top(8)
            self.flowbox.set_margin_bottom(8)
            self.flowbox.connect("child-activated", self.on_flowbox_activated)

            # GtkFlowBox never sets PRELIGHT on its children, so the :hover
            # style would never match; track the child under the pointer the
            # same way GtkListBox does.
            for box in (self.gridbox, self.flowbox):
                box.add_events(
                    Gdk.EventMask.POINTER_MOTION_MASK
                    | Gdk.EventMask.ENTER_NOTIFY_MASK
                    | Gdk.EventMask.LEAVE_NOTIFY_MASK
                )
                box.connect("motion-notify-event", self.on_tile_motion)
                box.connect("enter-notify-event", self.on_tile_motion)
                box.connect("leave-notify-event", self.on_tile_leave)
                box.connect("button-press-event", self.on_tiles_button)

            self.stack = Gtk.Stack()
            self.stack.set_transition_type(Gtk.StackTransitionType.NONE)
            for widget, name in (
                (self.listbox, "list"),
                (self.gridbox, "grid"),
                (self.flowbox, "columns"),
            ):
                self.stack.add_named(widget, name)
            scrolled.add(self.stack)

            self.status_label = Gtk.Label(xalign=0)
            self.status_label.set_margin_start(8)
            self.status_label.set_margin_end(8)
            self.status_label.set_margin_top(6)
            self.status_label.set_margin_bottom(6)
            self.status_label.get_style_context().add_class("dim-label")
            outer.pack_start(self.status_label, False, False, 0)

            self.reload()
            self.restore_geometry()
            self.restore_view()
            self._geometry: tuple[int, int, int, int] | None = None
            self.connect("configure-event", self.on_configure)
            self.connect("destroy", self.on_destroy)

        def restore_geometry(self) -> None:
            state = load_window_state()
            width = state.get("width")
            height = state.get("height")
            if (
                isinstance(width, int)
                and isinstance(height, int)
                and width >= 320
                and height >= 240
            ):
                self.set_default_size(width, height)

            if state.get("maximized"):
                self.maximize()
                return

            x = state.get("x")
            y = state.get("y")
            if (
                isinstance(x, int)
                and isinstance(y, int)
                and isinstance(width, int)
                and isinstance(height, int)
                and position_is_visible(x, y, width, height)
            ):
                self.move(x, y)

        def on_configure(self, _window, event) -> bool:
            x, y = self.get_position()
            self._geometry = (x, y, event.width, event.height)
            return False

        def on_destroy(self, _window) -> None:
            self.destroyed = True
            save_window_state(self, self._geometry, self.view_mode)

        def reload(self) -> None:
            for child in self.listbox.get_children():
                self.listbox.remove(child)
            for child in self.gridbox.get_children():
                self.gridbox.remove(child)
            for child in self.flowbox.get_children():
                self.flowbox.remove(child)
            self.icons.clear()
            self.hovered.clear()
            self.titles.clear()
            self.resources.clear()

            manifest, _ = parse_manifest()
            feed_url = manifest.get("feed_url")
            host = urlsplit(feed_url).hostname if isinstance(feed_url, str) else None
            self.set_title(f"RemoteApps - {host}" if host else "RemoteApps")
            resources = [
                item
                for item in manifest.get("resources", [])
                if isinstance(item, dict) and item.get("slug")
            ]
            resources.sort(
                key=lambda item: str(item.get("title") or item["slug"]).lower()
            )

            for resource in resources:
                row = ApplicationRow(resource)
                cell = ApplicationCell(resource)
                card = ApplicationCard(resource)
                self.listbox.add(row)
                self.gridbox.add(cell)
                self.flowbox.add(card)
                self.titles[str(resource["slug"])] = str(
                    resource.get("title") or resource["slug"]
                )
                self.resources[str(resource["slug"])] = resource
                for widget in (cell, card):
                    parent = widget.get_parent()
                    if parent is not None:
                        parent.get_style_context().add_class("app-tile")
                self.icons[str(resource["slug"])] = [
                    row.icon,
                    cell.icon,
                    card.icon,
                ]

            for slug in self.launches:
                self.set_busy(slug, True)

            count = len(resources)
            self.count_label.set_text(
                f"{count} {'application' if count == 1 else 'applications'}"
            )
            self.default_status = refresh_time_text(manifest.get("refreshed"))
            self.status_label.set_text(self.default_status)

            if not resources:
                row = Gtk.ListBoxRow(selectable=False, activatable=False)
                label = Gtk.Label(label="No applications yet. Press Refresh.")
                label.set_margin_top(24)
                label.set_margin_bottom(24)
                row.add(label)
                self.listbox.add(row)

            self.listbox.show_all()
            self.gridbox.show_all()
            self.flowbox.show_all()
            self.info_bar.hide()

        def restore_view(self) -> None:
            state = load_window_state()
            view = state.get("view")
            if view not in {"list", "grid", "columns"}:
                view = "list"
            self.view_mode = view
            self.view_combo.set_active_id(view)
            self.stack.set_visible_child_name(view)

        def on_view_changed(self, combo) -> None:
            mode = combo.get_active_id() or "list"
            self.view_mode = mode
            self.stack.set_visible_child_name(mode)
            self.clear_selection()

        def clear_selection(self) -> None:
            for box in (self.listbox, self.gridbox, self.flowbox):
                box.unselect_all()

        def set_busy(self, slug: str, busy: bool) -> None:
            for icon in self.icons.get(slug, []):
                icon.set_busy(busy)

        def child_at(self, box: Gtk.FlowBox, x: float, y: float):
            for child in box.get_children():
                alloc = child.get_allocation()
                if (
                    alloc.x <= x < alloc.x + alloc.width
                    and alloc.y <= y < alloc.y + alloc.height
                ):
                    return child
            return None

        def update_hover(self, box: Gtk.FlowBox, child) -> None:
            if self.hovered.get(box) is child:
                return
            previous = self.hovered.get(box)
            if previous is not None:
                previous.unset_state_flags(Gtk.StateFlags.PRELIGHT)
            self.hovered[box] = child
            if child is not None:
                child.set_state_flags(Gtk.StateFlags.PRELIGHT, False)

        def on_tile_motion(self, box: Gtk.FlowBox, event) -> bool:
            self.update_hover(box, self.child_at(box, event.x, event.y))
            return False

        def on_tile_leave(self, box: Gtk.FlowBox, _event) -> bool:
            self.update_hover(box, None)
            return False

        def launch_slug(self, slug: str) -> None:
            # Only one session may start at a time: a second activation while
            # an attempt is still indicated is ignored, silently, to avoid
            # racing sessions. An attempt whose indication expired no longer
            # blocks a new one.
            if any(not state["expired"] for state in self.launches.values()):
                return
            self.launch_serial += 1
            serial = self.launch_serial
            self.launches[slug] = {
                "serial": serial,
                "process": None,
                "attempt": 1,
                "expired": False,
                "done": False,
            }
            self.set_busy(slug, True)
            self.set_status(f"Connecting to {self.titles.get(slug, slug)}…")
            self.start_attempt(slug, serial, 1)

        def set_status(self, text: str) -> None:
            self.status_label.set_text(text)

        def current_launch(self, slug: str, serial: int, attempt: int):
            """The state of this exact attempt, or None if it was superseded."""
            state = self.launches.get(slug)
            if self.destroyed or state is None or state["done"]:
                return None
            if state["serial"] != serial or state["attempt"] != attempt:
                return None
            return state

        def start_attempt(self, slug: str, serial: int, attempt: int) -> None:
            if self.current_launch(slug, serial, attempt) is None:
                return
            threading.Thread(
                target=self.launch_worker,
                args=(slug, serial, attempt),
                daemon=True,
            ).start()

        def launch_worker(self, slug: str, serial: int, attempt: int) -> None:
            try:
                process = launch(slug)
            except AppError as exc:
                append_launch_log(f"launch {slug}: failed: {exc}")
                GLib.idle_add(
                    self.launch_failed, slug, serial, attempt, str(exc)
                )
            else:
                GLib.idle_add(
                    self.launch_started, slug, serial, attempt, process
                )

        def launch_started(
            self, slug: str, serial: int, attempt: int, process
        ) -> bool:
            state = self.current_launch(slug, serial, attempt)
            if state is None:
                return False
            state["process"] = process
            GLib.timeout_add(250, self.launch_poll, slug, serial, attempt)
            # FreeRDP reports neither the successful connection nor the
            # opening of the window, so the indication is dropped after the
            # deadline. The process stays watched: a failure can come after it.
            GLib.timeout_add(
                LAUNCH_INDICATION_MS, self.launch_expired, slug, serial, attempt
            )
            return False

        def retry_allowed(self, slug: str) -> bool:
            """A retry must not start while another session is starting."""
            return not any(
                other != slug and not state["expired"]
                for other, state in self.launches.items()
            )

        def launch_poll(self, slug: str, serial: int, attempt: int) -> bool:
            state = self.current_launch(slug, serial, attempt)
            if state is None:
                return False
            process = state["process"]
            code = process.poll() if process is not None else None
            if code is None:
                return True
            self.set_busy(slug, False)
            outcome = exit_outcome(process, code)
            if outcome == "connection" and attempt < 4 and self.retry_allowed(slug):
                state["attempt"] = attempt + 1
                state["process"] = None
                # Waiting does not hold the launch slot: the user may start
                # another application meanwhile.
                state["expired"] = True
                self.set_status(f"Server busy, retrying (attempt {attempt + 1}/4)…")
                GLib.timeout_add(
                    LAUNCH_RETRY_DELAY_MS,
                    self.retry_launch,
                    slug,
                    serial,
                    attempt + 1,
                )
                return False
            if outcome != "closed":
                self.show_error(
                    f"Connection failed: xfreerdp exited with code {code}. "
                    f"Details in {DATA_DIR / LAUNCH_LOG_NAME}."
                )
            self.finish_launch(slug, serial)
            return False

        def retry_launch(self, slug: str, serial: int, attempt: int) -> bool:
            state = self.current_launch(slug, serial, attempt)
            if state is None:
                return False
            if not self.retry_allowed(slug):
                append_launch_log(
                    f"launch {slug}: retry skipped, another launch is starting"
                )
                self.finish_launch(slug, serial)
                return False
            state["expired"] = False
            self.set_busy(slug, True)
            self.set_status(
                f"Connecting to {self.titles.get(slug, slug)}… "
                f"(attempt {attempt}/4)"
            )
            self.start_attempt(slug, serial, attempt)
            return False

        def launch_expired(self, slug: str, serial: int, attempt: int) -> bool:
            state = self.current_launch(slug, serial, attempt)
            if state is None:
                return False
            state["expired"] = True
            self.set_busy(slug, False)
            if not self.refreshing:
                self.set_status(self.default_status)
            return False

        def launch_failed(
            self, slug: str, serial: int, attempt: int, message: str
        ) -> bool:
            state = self.current_launch(slug, serial, attempt)
            if state is None:
                return False
            self.finish_launch(slug, serial)
            self.show_error(message)
            return False

        def finish_launch(self, slug: str, serial: int) -> None:
            state = self.launches.get(slug)
            if state is None or state["serial"] != serial:
                return
            self.launches.pop(slug, None)
            state["done"] = True
            self.set_busy(slug, False)
            if not self.refreshing:
                self.set_status(self.default_status)

        def on_row_activated(self, _listbox, row: ApplicationRow) -> None:
            self.launch_slug(row.slug)

        def on_list_button(self, box: Gtk.ListBox, event) -> bool:
            if event.button != 3:
                return False
            row = box.get_row_at_y(int(event.y))
            slug = getattr(row, "slug", None)
            if slug:
                self.popup_details(str(slug), event)
                return True
            return False

        def on_tiles_button(self, box: Gtk.FlowBox, event) -> bool:
            if event.button != 3:
                return False
            child = self.child_at(box, event.x, event.y)
            widget = child.get_child() if child is not None else None
            slug = getattr(widget, "slug", None)
            if slug:
                self.popup_details(str(slug), event)
                return True
            return False

        def popup_details(self, slug: str, event) -> None:
            menu = Gtk.Menu()
            shortcut_item = Gtk.MenuItem(label="Create desktop shortcut")
            shortcut_item.connect(
                "activate", lambda _item: self.create_shortcut(slug)
            )
            menu.append(shortcut_item)
            item = Gtk.MenuItem(label="Details…")
            item.connect("activate", lambda _item: self.show_details(slug))
            menu.append(item)
            menu.attach_to_widget(self)
            menu.show_all()
            menu.popup_at_pointer(event)
            self.menu = menu

        def create_shortcut(self, slug: str) -> None:
            try:
                path = create_desktop_shortcut(slug)
            except AppError as exc:
                self.show_error(str(exc))
                return
            self.set_status(f"Desktop shortcut created: {display_path(path)}")

        def show_details(self, slug: str) -> None:
            resource = self.resources.get(slug)
            if resource is None:
                return
            dialog = Gtk.Dialog(
                title="Application details", transient_for=self, modal=True
            )
            dialog.add_button("Close", Gtk.ResponseType.CLOSE)
            dialog.set_default_size(680, -1)
            grid = Gtk.Grid(row_spacing=6, column_spacing=12)
            grid.set_border_width(12)
            dialog.get_content_area().add(grid)
            for row, (label, value) in enumerate(application_details(resource)):
                name = Gtk.Label(xalign=0)
                name.set_markup(f"<b>{GLib.markup_escape_text(label)}</b>")
                name.set_valign(Gtk.Align.START)
                text = Gtk.Label(xalign=0, label=value)
                text.set_selectable(True)
                text.set_line_wrap(True)
                text.set_max_width_chars(60)
                grid.attach(name, 0, row, 1, 1)
                grid.attach(text, 1, row, 1, 1)
            dialog.show_all()
            dialog.run()
            dialog.destroy()

        def on_grid_activated(self, _box, child) -> None:
            cell = child.get_child()
            slug = getattr(cell, "slug", None)
            if slug:
                self.launch_slug(str(slug))

        def on_flowbox_activated(self, _box, child) -> None:
            card = child.get_child()
            slug = getattr(card, "slug", None)
            if slug:
                self.launch_slug(str(slug))

        def on_refresh(self, _button) -> None:
            self.refreshing = True
            self.refresh_button.set_sensitive(False)
            self.status_label.set_text("Refreshing…")
            self.info_bar.hide()
            threading.Thread(target=self.refresh_worker, daemon=True).start()

        def refresh_worker(self) -> None:
            try:
                result = refresh()
            except AppError as exc:
                GLib.idle_add(self.refresh_failed, str(exc))
            else:
                GLib.idle_add(self.refresh_done, result)

        def refresh_done(self, _result: RefreshResult) -> bool:
            self.refreshing = False
            self.refresh_button.set_sensitive(True)
            self.reload()
            return False

        def refresh_failed(self, message: str) -> bool:
            self.refreshing = False
            self.refresh_button.set_sensitive(True)
            self.status_label.set_text("Refresh failed")
            self.show_error(message)
            return False

        def show_error(self, message: str) -> None:
            self.info_label.set_text(message)
            self.info_bar.set_message_type(Gtk.MessageType.ERROR)
            self.info_bar.set_no_show_all(False)
            self.info_bar.show_all()
            self.info_bar.set_no_show_all(True)

        def on_account(self, _button) -> None:
            config = load_config()
            redirections = config.get("redirections")
            if not isinstance(redirections, dict):
                redirections = {}
            printer_mode = str(redirections.get("printers", "none"))
            if printer_mode not in {"none", "default", "all", "custom"}:
                printer_mode = "none"

            dialog = Gtk.Dialog(
                title="Configuration", transient_for=self, modal=True
            )
            dialog.set_default_size(720, -1)
            dialog.add_buttons(
                "Cancel", Gtk.ResponseType.CANCEL, "Save", Gtk.ResponseType.OK
            )
            dialog.set_default_response(Gtk.ResponseType.OK)

            grid = Gtk.Grid(row_spacing=8, column_spacing=12)
            grid.set_border_width(12)
            grid.set_hexpand(True)
            dialog.get_content_area().add(grid)

            feed_entry = Gtk.Entry(text=config.get("feed_url", ""))
            feed_entry.set_width_chars(64)
            feed_entry.set_hexpand(True)
            account_entry = Gtk.Entry(text=config.get("username", ""))
            account_entry.set_placeholder_text(r"user, DOMAIN\user or user@domain")
            account_entry.set_hexpand(True)
            domain_entry = Gtk.Entry(text=config.get("domain", ""))
            domain_entry.set_hexpand(True)
            domain_entry.set_tooltip_text(
                "Used when the account has no domain; ignored otherwise"
            )

            def update_domain_sensitivity(*_args) -> None:
                text = account_entry.get_text().strip()
                domain_entry.set_sensitive("\\" not in text and "@" not in text)

            account_entry.connect("changed", update_domain_sensitivity)

            password_entry = Gtk.Entry(visibility=False)
            password_entry.set_input_purpose(Gtk.InputPurpose.PASSWORD)
            password_entry.set_placeholder_text(
                "leave empty to keep the current password"
            )
            password_entry.set_hexpand(True)
            show_password = Gtk.CheckButton(label="Show password")
            show_password.connect(
                "toggled",
                lambda button: password_entry.set_visibility(button.get_active()),
            )

            clipboard_check = Gtk.CheckButton(label="Share the clipboard")
            clipboard_check.set_active(redirections.get("clipboard", True) is not False)

            printer_combo = Gtk.ComboBoxText()
            for value, label in (
                ("none", "None"),
                ("default", "Default printer"),
                ("all", "All printers"),
                ("custom", "Custom printer…"),
            ):
                printer_combo.append(value, label)
            printer_combo.set_active_id(printer_mode)

            printer_name_combo = Gtk.ComboBoxText.new_with_entry()
            for name in cups_printers():
                printer_name_combo.append_text(name)
            saved_name = str(redirections.get("printer_name", ""))
            if saved_name:
                printer_name_combo.get_child().set_text(saved_name)
            printer_name_combo.set_sensitive(printer_mode == "custom")
            printer_combo.connect(
                "changed",
                lambda *_args: printer_name_combo.set_sensitive(
                    printer_combo.get_active_id() == "custom"
                ),
            )

            directory_entry = Gtk.Entry(text=str(redirections.get("directory") or ""))
            directory_entry.set_hexpand(True)
            browse_button = Gtk.Button(label="Browse…")
            directory_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            directory_box.pack_start(directory_entry, True, True, 0)
            directory_box.pack_start(browse_button, False, False, 0)

            def browse_directory(_button) -> None:
                chooser = Gtk.FileChooserDialog(
                    title="Shared directory",
                    transient_for=dialog,
                    action=Gtk.FileChooserAction.SELECT_FOLDER,
                )
                chooser.add_buttons(
                    "Cancel", Gtk.ResponseType.CANCEL, "Select", Gtk.ResponseType.OK
                )
                if directory_entry.get_text():
                    chooser.set_filename(directory_entry.get_text())
                if chooser.run() == Gtk.ResponseType.OK:
                    directory_entry.set_text(chooser.get_filename() or "")
                chooser.destroy()

            browse_button.connect("clicked", browse_directory)

            error_label = Gtk.Label(xalign=0)
            error_label.set_line_wrap(True)
            error_label.get_style_context().add_class("error")
            error_label.set_no_show_all(True)

            row = 0

            def add_row(label: str, widget, colspan: int = 1) -> None:
                nonlocal row
                grid.attach(Gtk.Label(label=label, xalign=0), 0, row, 1, 1)
                grid.attach(widget, 1, row, colspan, 1)
                if isinstance(widget, Gtk.Entry):
                    widget.set_activates_default(True)
                row += 1

            add_row("Feed URL or host", feed_entry)
            add_row("Account", account_entry)
            add_row("Domain (optional)", domain_entry)
            add_row("Password", password_entry)
            add_row("", show_password)
            change_password_button = Gtk.Button(label="Change…")
            change_password_button.set_tooltip_text(
                "Change the account password on the RD Web server"
            )
            change_password_button.connect(
                "clicked",
                lambda _button: self.open_change_password_dialog(dialog),
            )
            add_row("Server password", change_password_button)

            separator = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
            grid.attach(separator, 0, row, 2, 1)
            row += 1
            heading = Gtk.Label(xalign=0)
            heading.set_markup("<b>Redirections</b>")
            grid.attach(heading, 0, row, 2, 1)
            row += 1

            add_row("Clipboard", clipboard_check)
            add_row("Printers", printer_combo)
            add_row("Printer name", printer_name_combo)
            add_row("Shared directory", directory_box)
            grid.attach(error_label, 1, row, 1, 1)

            update_domain_sensitivity()
            dialog.show_all()
            while True:
                if dialog.run() != Gtk.ResponseType.OK:
                    dialog.destroy()
                    return

                mode = printer_combo.get_active_id() or "none"
                name = ""
                if mode == "custom":
                    child = printer_name_combo.get_child()
                    name = child.get_text().strip() if child is not None else ""
                    if not name:
                        error_label.set_text(
                            "a printer name is required for a custom printer"
                        )
                        error_label.show()
                        continue
                    if not re.fullmatch(r"[A-Za-z0-9._@-]+", name):
                        error_label.set_text("invalid printer name")
                        error_label.show()
                        continue

                directory_text = directory_entry.get_text().strip()
                directory_value = None
                if directory_text:
                    path = Path(directory_text).expanduser()
                    if not path.is_absolute() or not path.is_dir():
                        error_label.set_text(
                            "the shared directory must be an existing absolute path"
                        )
                        error_label.show()
                        continue
                    directory_value = str(path)

                try:
                    save_account_config(
                        feed_entry.get_text().strip(),
                        account_entry.get_text().strip(),
                        domain_entry.get_text().strip(),
                        password_entry.get_text(),
                        {
                            "clipboard": clipboard_check.get_active(),
                            "printers": mode,
                            "printer_name": name,
                            "directory": directory_value,
                        },
                    )
                except AppError as exc:
                    error_label.set_text(str(exc))
                    error_label.show()
                    continue
                break

            dialog.destroy()
            self.reload()
            self.status_label.set_text("Configuration saved. Refreshing…")
            self.on_refresh(None)

        def open_change_password_dialog(self, parent) -> None:
            config = load_config()
            if not config.get("username"):
                self.show_error("No account configured; run login first.")
                return
            account = account_name(
                config.get("domain", ""), config["username"]
            )

            dialog = Gtk.Dialog(
                title="Change server password", transient_for=parent, modal=True
            )
            dialog.set_default_size(560, -1)
            dialog.add_buttons(
                "Cancel",
                Gtk.ResponseType.CANCEL,
                "Change password",
                Gtk.ResponseType.OK,
            )
            dialog.set_default_response(Gtk.ResponseType.OK)

            grid = Gtk.Grid(row_spacing=8, column_spacing=12)
            grid.set_border_width(12)
            grid.set_hexpand(True)
            dialog.get_content_area().add(grid)

            account_label = Gtk.Label(xalign=0, label=account)
            account_label.set_selectable(True)

            password_entry = Gtk.Entry(visibility=False)
            password_entry.set_input_purpose(Gtk.InputPurpose.PASSWORD)
            password_entry.set_placeholder_text("new password")
            password_entry.set_hexpand(True)
            password_entry.set_activates_default(True)

            confirm_entry = Gtk.Entry(visibility=False)
            confirm_entry.set_input_purpose(Gtk.InputPurpose.PASSWORD)
            confirm_entry.set_placeholder_text("repeat the new password")
            confirm_entry.set_hexpand(True)
            confirm_entry.set_activates_default(True)

            show_password = Gtk.CheckButton(label="Show password")

            def on_show_toggled(button) -> None:
                visible = button.get_active()
                password_entry.set_visibility(visible)
                confirm_entry.set_visibility(visible)

            show_password.connect("toggled", on_show_toggled)

            generate_button = Gtk.Button(label="Generate…")
            generate_button.set_tooltip_text(
                "Show the options and generate a random password"
            )

            generator_frame = Gtk.Frame(label="Password generator")
            generator_frame.set_no_show_all(True)
            generator_frame.set_margin_top(4)
            generator_box = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL, spacing=8
            )
            generator_box.set_border_width(8)
            generator_frame.add(generator_box)

            length_row = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL, spacing=8
            )
            length_label = Gtk.Label(label="Length", xalign=0)
            length_label.set_hexpand(True)
            length_row.pack_start(length_label, True, True, 0)
            length_spin = Gtk.SpinButton.new_with_range(
                PASSWORD_MIN_LENGTH, PASSWORD_MAX_LENGTH, 1
            )
            length_spin.set_numeric(True)
            length_spin.set_value(PASSWORD_DEFAULT_LENGTH)
            length_spin.set_tooltip_text(
                f"Number of characters ({PASSWORD_MIN_LENGTH} "
                f"to {PASSWORD_MAX_LENGTH})."
            )
            length_row.pack_end(length_spin, False, False, 0)
            generator_box.pack_start(length_row, False, False, 0)

            options_grid = Gtk.Grid(column_spacing=12, row_spacing=4)
            generator_box.pack_start(options_grid, False, False, 0)
            lower_check = Gtk.CheckButton(label="Lowercase (a-z)")
            lower_check.set_active(True)
            options_grid.attach(lower_check, 0, 0, 1, 1)
            upper_check = Gtk.CheckButton(label="Uppercase (A-Z)")
            upper_check.set_active(True)
            options_grid.attach(upper_check, 1, 0, 1, 1)
            digits_check = Gtk.CheckButton(label="Digits (0-9)")
            digits_check.set_active(True)
            options_grid.attach(digits_check, 0, 1, 1, 1)
            symbols_check = Gtk.CheckButton(label="Symbols")
            symbols_check.set_active(False)
            symbols_check.set_tooltip_text(
                "ASCII symbols without space, quotes, backslash or apostrophe"
            )
            options_grid.attach(symbols_check, 1, 1, 1, 1)

            generator_error = Gtk.Label(xalign=0)
            generator_error.set_line_wrap(True)
            generator_error.set_no_show_all(True)
            generator_error.get_style_context().add_class("error")
            generator_box.pack_start(generator_error, False, False, 0)

            def regenerate() -> None:
                try:
                    generated = generate_password(
                        int(length_spin.get_value()),
                        lower_check.get_active(),
                        upper_check.get_active(),
                        digits_check.get_active(),
                        symbols_check.get_active(),
                    )
                except AppError as exc:
                    generator_error.set_text(str(exc))
                    generator_error.show()
                    return
                generator_error.hide()
                password_entry.set_text(generated)
                confirm_entry.set_text(generated)
                show_password.set_active(True)

            def on_generate_clicked(_button) -> None:
                if not generator_frame.get_visible():
                    # The frame carries no_show_all, so show its children too.
                    generator_frame.show()
                    generator_frame.get_child().show_all()
                regenerate()

            def on_generator_option_changed(_widget) -> None:
                if generator_frame.get_visible():
                    regenerate()

            generate_button.connect("clicked", on_generate_clicked)
            length_spin.connect("value-changed", on_generator_option_changed)
            for check in (
                lower_check,
                upper_check,
                digits_check,
                symbols_check,
            ):
                check.connect("toggled", on_generator_option_changed)

            error_label = Gtk.Label(xalign=0)
            error_label.set_line_wrap(True)
            error_label.set_no_show_all(True)
            error_label.get_style_context().add_class("error")

            row = 0

            def add_row(label: str, widget, colspan: int = 1) -> None:
                nonlocal row
                grid.attach(Gtk.Label(label=label, xalign=0), 0, row, 1, 1)
                grid.attach(widget, 1, row, colspan, 1)
                if isinstance(widget, Gtk.Entry):
                    widget.set_activates_default(True)
                row += 1

            add_row("Account", account_label)
            add_row("New password", password_entry)
            password_actions = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL, spacing=8
            )
            password_actions.pack_start(show_password, False, False, 0)
            password_actions.pack_end(generate_button, False, False, 0)
            add_row("", password_actions)
            add_row("Confirm new password", confirm_entry)
            grid.attach(generator_frame, 0, row, 2, 1)
            row += 1
            grid.attach(error_label, 0, row, 2, 1)

            dialog.show_all()
            while True:
                if dialog.run() != Gtk.ResponseType.OK:
                    dialog.destroy()
                    return

                new_password = password_entry.get_text()
                confirm_password = confirm_entry.get_text()
                if not new_password:
                    error_label.set_text("Enter a new password.")
                    error_label.show()
                    continue
                if new_password != confirm_password:
                    error_label.set_text("The new passwords do not match.")
                    error_label.show()
                    continue

                error_label.hide()
                outcome: dict[str, str] = {}
                dialog.set_deletable(False)
                dialog.set_response_sensitive(Gtk.ResponseType.OK, False)
                dialog.set_response_sensitive(Gtk.ResponseType.CANCEL, False)

                def worker(password=new_password) -> None:
                    try:
                        outcome["account"] = change_account_password(password)
                    except Exception as exc:
                        outcome["error"] = str(exc)
                    finally:
                        GLib.idle_add(finish)

                def finish() -> bool:
                    dialog.response(Gtk.ResponseType.APPLY)
                    return False

                threading.Thread(target=worker, daemon=True).start()
                dialog.run()
                dialog.set_deletable(True)
                dialog.set_response_sensitive(Gtk.ResponseType.OK, True)
                dialog.set_response_sensitive(Gtk.ResponseType.CANCEL, True)
                if "error" in outcome:
                    error_label.set_text(outcome["error"])
                    error_label.show()
                    continue
                if "account" not in outcome:
                    error_label.set_text("The password change did not complete.")
                    error_label.show()
                    continue
                break

            dialog.destroy()
            self.status_label.set_text(
                f"Password changed for {outcome['account']}."
            )

    install_css()
    window = ManagementWindow()
    window.connect("destroy", Gtk.main_quit)
    window.show_all()
    Gtk.main()


def cmd_gui(_args: argparse.Namespace) -> None:
    run_gui()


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

    change = sub.add_parser(
        "change-password", help="change the account password on the server"
    )
    change.add_argument(
        "--password-stdin",
        action="store_true",
        help="read the new password from standard input instead of the terminal",
    )
    change.set_defaults(func=cmd_change_password)

    refresh = sub.add_parser(
        "refresh", help="fetch the feed and write the launchers"
    )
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
    try:
        args.func(args)
    except AppError as exc:
        raise SystemExit(f"{APP_ID}: {exc}")
    except KeyboardInterrupt:
        raise SystemExit(130)


if __name__ == "__main__":
    main()
