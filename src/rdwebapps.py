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
import base64
import binascii
import fcntl
import getpass
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn
from urllib.parse import urlsplit

APP_ID = "rdwebapps"
KEYRING_SERVICE = "rdwebapps"
FEED_PATH = "/RDWeb/Feed/webfeed.aspx"
LAUNCHER_PREFIX = "rdwebapps-"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

CONFIG_HOME = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
DATA_HOME = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
CONFIG_PATH = CONFIG_HOME / APP_ID / "config.json"
DATA_DIR = DATA_HOME / APP_ID
ICONS_DIR = DATA_DIR / "icons"
APPLICATIONS_DIR = DATA_HOME / "applications"
MANIFEST_PATH = DATA_DIR / "manifest.json"


def fail(message: str) -> NoReturn:
    raise SystemExit(f"{APP_ID}: {message}")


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


# --- Feed retrieval ---------------------------------------------------------


def curl_escape(value: str) -> str:
    """Escape a value placed between double quotes in a curl config file."""
    return value.replace("\\", "\\\\").replace('"', '\\"')


def build_curl_config(feed_url: str, account: str, password: str) -> str:
    lines = [
        f'url = "{curl_escape(feed_url)}"',
        f'user = "{curl_escape(f"{account}:{password}")}"',
        'header = "Accept: application/xml, text/xml;q=0.9, */*;q=0.1"',
        "silent",
        "show-error",
        "location",
        "max-redirs = 5",
        'proto-redir = "=https"',
        "ntlm",
        "http1.1",
        "connect-timeout = 15",
        "max-time = 60",
        "",
    ]
    return "\n".join(lines)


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


def fetch_feed(feed_url: str, account: str, password: str) -> FeedResponse:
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
                input=build_curl_config(feed_url, account, password),
                text=True,
                capture_output=True,
                check=False,
            )
        except FileNotFoundError:
            fail("curl is not installed")

        if result.returncode != 0:
            detail = result.stderr.strip() or f"curl exit code {result.returncode}"
            fail(f"cannot reach the feed: {detail}")

        meta = result.stdout.rstrip("\n").split("\t")
        status = meta[0] if meta else ""
        content_type = meta[1] if len(meta) > 1 else ""
        effective_url = meta[2] if len(meta) > 2 else ""

        if status == "401":
            fail("the server rejected the credentials (HTTP 401); run login again")
        if status == "403":
            fail("the server denied access (HTTP 403)")
        if status != "200":
            fail(f"unexpected HTTP status: {status or 'none'} from {effective_url or feed_url}")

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


def parse_feed(data: bytes, context: str = "") -> tuple[list[dict[str, object]], int]:
    """Return (RemoteApp resources, skipped non-RemoteApp resources)."""
    suffix = f" ({context})" if context else ""
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        fail(f"invalid feed XML: {exc}{suffix}; received {preview(data)}")

    root_name = local_name(root.tag).lower()
    if root_name == "html":
        fail(f"the server returned an HTML page instead of the feed{suffix}")
    if root_name != "workspace":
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
        if not rdp:
            warn(f"resource {resource_id} has no RDP content; ignored")
            continue

        title = child_text(element, "Title") or resource_id
        icon_text = child_text(element, "IconContents")
        icon = decode_icon(icon_text, title)

        resources.append(
            {
                "id": resource_id,
                "title": title,
                "type": resource_type or "Microsoft.RemoteApp",
                "rdp": rdp,
                "icon": icon,
            }
        )
        seen.add(resource_id)

    return resources, skipped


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


def desktop_entry(resource: dict[str, object], feed_host: str) -> str:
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
        "Categories=Network;\n"
        "StartupNotify=true\n"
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


def cmd_refresh(_args: argparse.Namespace) -> None:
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

        body = fetch_feed(feed_url, account, password)
        if not body.body.lstrip().startswith(b"<"):
            fail(
                "the server returned something that is not XML "
                f"({body.describe()}): {preview(body.body)}"
            )
        resources, skipped = parse_feed(body.body, body.describe())
        if not resources:
            fail("the feed contains no RemoteApp; nothing changed")

        _, previous = parse_manifest()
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
                desktop_entry(resource, host),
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

    print(
        f"Refreshed {len(resources)} "
        f"{'application' if len(resources) == 1 else 'applications'} from {host}: "
        f"{icons} {'icon' if icons == 1 else 'icons'}, {removed} removed."
    )
    if skipped:
        print(
            f"Skipped {skipped} published "
            f"{'resource' if skipped == 1 else 'resources'} that are not RemoteApps "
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


def not_implemented(name: str) -> None:
    raise SystemExit(f"{name}: not implemented yet (see TODO.md)")


def cmd_launch(_args: argparse.Namespace) -> None:
    not_implemented("launch")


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
    args.func(args)


if __name__ == "__main__":
    main()
