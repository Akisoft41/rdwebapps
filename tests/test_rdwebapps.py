# SPDX-License-Identifier: MIT
"""Tests for the rdwebapps module.

Run from the repository root:

    python3 -m unittest discover -s tests

They touch neither the network nor the keyring, and redirect every generated
path to a temporary directory.
"""
import argparse
import base64
import contextlib
import io
import json
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

import rdwebapps  # noqa: E402

ICON = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQ"
    "AAAABJRU5ErkJggg=="
)
ICON_BYTES = base64.b64decode(ICON)
FEED_URL = "https://rds.example.com/RDWeb/Feed/webfeed.aspx"


def make_app(resource_id, title, program, icon=None):
    icon_xml = f"      <IconContents>{icon}</IconContents>\n" if icon else ""
    return (
        f'    <Resource ID="{resource_id}" Type="Microsoft.RemoteApp">\n'
        f"      <Title>{title}</Title>\n"
        "      <RDPFileContents>full address:s:rds.example.com\n"
        f"remoteapplicationprogram:s:||{program}\n"
        "</RDPFileContents>\n"
        f"{icon_xml}"
        "    </Resource>\n"
    )


def make_feed(*resources, extra="", namespace=True):
    xmlns = ' xmlns="http://schemas.microsoft.com/termserv/2012"' if namespace else ""
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f"<Workspace{xmlns}>\n"
        "  <ResourceCollection>\n"
        f"{''.join(resources)}{extra}"
        "  </ResourceCollection>\n"
        "</Workspace>\n"
    ).encode()


DESKTOP_RESOURCE = (
    '    <Resource ID="res-3" Type="Microsoft.RDP">\n'
    "      <Title>Full desktop</Title>\n"
    "      <RDPFileContents>full address:s:rds.example.com\n"
    "</RDPFileContents>\n"
    "    </Resource>\n"
)
BROKEN_RESOURCE = (
    '    <Resource ID="res-4" Type="Microsoft.RemoteApp">\n'
    "      <Title>Broken</Title>\n"
    "    </Resource>\n"
)
FEED = make_feed(
    make_app("res-1", "Comptabilit\u00e9", "acc", ICON),
    make_app("res-2", "Calculator", "calc"),
    extra=DESKTOP_RESOURCE + BROKEN_RESOURCE,
)


class CategoryTests(unittest.TestCase):
    def test_category_name(self):
        self.assertEqual("RemoteApps", rdwebapps.category_name({}))
        self.assertEqual("RemoteApps", rdwebapps.category_name({"category": "  RemoteApps  "}))
        self.assertEqual("", rdwebapps.category_name({"category": ""}))
        self.assertEqual("Bureau distant", rdwebapps.category_name({"category": "Bureau distant"}))

    def test_category_token(self):
        self.assertEqual("RDWebApps;", rdwebapps.category_token({}))
        self.assertEqual("Network;", rdwebapps.category_token({"category": " "}))


class FeedTests(unittest.TestCase):
    def test_normalize_feed_url(self):
        expected = "https://rds.example.com/RDWeb/Feed/webfeed.aspx"
        for value in [
            "rds.example.com",
            "  rds.example.com  ",
            "https://rds.example.com",
            "https://rds.example.com/",
            "https://rds.example.com/RDWeb",
            "https://rds.example.com/RDWeb/Feed",
            "https://rds.example.com/RDWeb/Feed/webfeed.aspx/",
        ]:
            self.assertEqual(expected, rdwebapps.normalize_feed_url(value), value)

    def test_normalize_feed_url_keeps_port_and_lowercases_host(self):
        self.assertEqual(
            "https://rds.example.com:8443/RDWeb/Feed/webfeed.aspx",
            rdwebapps.normalize_feed_url("https://RDS.Example.COM:8443/RDWeb"),
        )

    def test_normalize_feed_url_rejects(self):
        for value in [
            "",
            "http://rds.example.com",
            "https://alice:secret@rds.example.com",
            "https://rds.example.com/other",
            "https://rds.example.com/RDWeb?x=1",
        ]:
            with self.assertRaises(rdwebapps.AppError, msg=value):
                rdwebapps.normalize_feed_url(value)

    def test_split_account(self):
        self.assertEqual(("EXAMPLE", "alice"), rdwebapps.split_account(r"EXAMPLE\alice"))
        self.assertEqual(("", "alice@example.com"), rdwebapps.split_account("alice@example.com"))
        self.assertEqual(("", "alice"), rdwebapps.split_account("alice"))
        self.assertEqual(("EXAMPLE", ""), rdwebapps.split_account("EXAMPLE\\"))

    def test_curl_config_escapes_credentials(self):
        config = rdwebapps.build_curl_config(
            FEED_URL, r"EXAMPLE\alice", 'p"a\\ss'
        )
        self.assertIn(f'url = "{FEED_URL}"', config)
        self.assertIn('user = "EXAMPLE\\\\alice:p\\"a\\\\ss"', config)
        self.assertIn("ntlm", config)
        self.assertIn("http1.1", config)
        self.assertIn('proto-redir = "=https"', config)
        self.assertNotIn("cookie", config)

    def test_curl_config_sends_the_login_cookie(self):
        config = rdwebapps.build_curl_config(
            FEED_URL, "alice", "secret", cookie=".ASPXAUTH=ABC"
        )
        self.assertIn('cookie = ".ASPXAUTH=ABC"', config)

    def test_resource_requests_use_a_shorter_budget(self):
        config = rdwebapps.build_curl_config(
            FEED_URL, "alice", "secret", **rdwebapps.RESOURCE_REQUEST
        )
        self.assertIn("max-time = 20", config)
        self.assertIn("connect-timeout = 8", config)
        self.assertIn("retry = 1", config)
        self.assertIn("retry-max-time = 45", config)

    def test_parse_feed(self):
        resources, skipped = rdwebapps.parse_feed(FEED)
        self.assertEqual(["res-1", "res-2"], [r["id"] for r in resources])
        self.assertEqual(1, skipped)
        self.assertEqual("Comptabilit\u00e9", resources[0]["title"])
        self.assertEqual(ICON_BYTES, resources[0]["icon"])
        self.assertIsNone(resources[1]["icon"])

    def test_parse_feed_accepts_bom_and_resource_collection_root(self):
        body = b"\xef\xbb\xbf" + FEED.replace(
            b"<Workspace", b"<ResourceCollection"
        ).replace(b"</Workspace>", b"</ResourceCollection>")
        resources, skipped = rdwebapps.parse_feed(body)
        self.assertEqual(["res-1", "res-2"], [r["id"] for r in resources])
        self.assertEqual(1, skipped)

    def test_parse_feed_without_namespace(self):
        feed = make_feed(make_app("res-1", "Calculator", "calc"), namespace=False)
        resources, skipped = rdwebapps.parse_feed(feed)
        self.assertEqual(["res-1"], [r["id"] for r in resources])
        self.assertEqual(0, skipped)

    def test_parse_feed_ignores_non_png_icon(self):
        fake = base64.b64encode(b"GIF89a").decode()
        feed = make_feed(make_app("res-1", "Calculator", "calc", fake))
        resources, _ = rdwebapps.parse_feed(feed)
        self.assertIsNone(resources[0]["icon"])

    def test_parse_feed_rejects_html(self):
        with self.assertRaises(rdwebapps.AppError) as raised:
            rdwebapps.parse_feed(b"<html><body>login</body></html>")
        self.assertIn("HTML page", str(raised.exception))

    def test_parse_feed_rejects_another_document(self):
        with self.assertRaises(rdwebapps.AppError) as raised:
            rdwebapps.parse_feed(b"<foo/>")
        self.assertIn("not an RD Web feed", str(raised.exception))

    def test_assign_slugs_is_stable_and_unique(self):
        resources = [
            {"id": "a", "title": "App"},
            {"id": "b", "title": "app"},
            {"id": "c", "title": "\u65e5\u672c\u8a9e"},
        ]
        rdwebapps.assign_slugs(resources, {})
        self.assertEqual(["app", "app-2", "app-3"], [r["slug"] for r in resources])

        renamed = [{"id": "a", "title": "Accounting"}]
        rdwebapps.assign_slugs(renamed, {"a": {"id": "a", "slug": "app"}})
        self.assertEqual("app", renamed[0]["slug"])


REFERENCED_FEED = b"""<?xml version="1.0" encoding="utf-8"?>
<ResourceCollection PubDate="2026-12-06T21:22:54Z" SchemaVersion="1.0"
    xmlns="http://schemas.microsoft.com/termserv/2012">
  <Publisher Name="Example" ID="pub">
    <Resources>
      <Resource ID="rid" Alias="calc-Example" Title="Calculator" Type="RemoteApp">
        <Icons>
          <IconRaw FileType="Ico" FileURL="/RDWeb/Feed/rdp/calc.ico"/>
          <Icon32 Dimensions="32x32" FileType="Png"
              FileURL="/RDWeb/Feed/rdp/calc_32x32.png"/>
        </Icons>
        <FileExtensions/>
        <HostingTerminalServers>
          <HostingTerminalServer>
            <ResourceFile FileExtension=".rdp" URL="/RDWeb/Feed/rdp/calc.rdp"/>
            <TerminalServerRef Ref="broker.example.com"/>
          </HostingTerminalServer>
        </HostingTerminalServers>
      </Resource>
      <Resource ID="desk" Title="Desktop" Type="Desktop">
        <HostingTerminalServers>
          <HostingTerminalServer>
            <ResourceFile FileExtension=".rdp" URL="/RDWeb/Feed/rdp/desk.rdp"/>
          </HostingTerminalServer>
        </HostingTerminalServers>
      </Resource>
    </Resources>
  </Publisher>
</ResourceCollection>
"""


class ResourceAddressTests(unittest.TestCase):
    def test_parse_referenced_schema(self):
        resources, skipped = rdwebapps.parse_feed(REFERENCED_FEED)
        self.assertEqual(["rid"], [r["id"] for r in resources])
        self.assertEqual(1, skipped)
        resource = resources[0]
        self.assertEqual("Calculator", resource["title"])
        self.assertIsNone(resource["rdp"])
        self.assertEqual("/RDWeb/Feed/rdp/calc.rdp", resource["rdp_url"])
        self.assertEqual("/RDWeb/Feed/rdp/calc_32x32.png", resource["icon_url"])

    def test_resolve_resource_url(self):
        resolve = rdwebapps.resolve_resource_url
        expected = "https://rds.example.com/RDWeb/x.rdp"
        self.assertEqual(expected, resolve(FEED_URL, "/RDWeb/x.rdp"))
        self.assertEqual(expected, resolve(FEED_URL, expected))
        for candidate in [
            "",
            "http://rds.example.com/RDWeb/x.rdp",
            "https://evil.example.com/RDWeb/x.rdp",
            "//evil.example.com/RDWeb/x.rdp",
        ]:
            self.assertIsNone(resolve(FEED_URL, candidate), candidate)

    def test_decode_text(self):
        decode = rdwebapps.decode_text
        self.assertEqual("hello", decode(b"hello"))
        self.assertEqual("hello", decode(b"\xef\xbb\xbfhello"))
        self.assertEqual("hello", decode("hello".encode("utf-16")))
        self.assertEqual("caf\u00e9", decode("caf\u00e9".encode("cp1252")))

    def test_materialize_downloads_rdp_and_icon(self):
        resources, _ = rdwebapps.parse_feed(REFERENCED_FEED)
        calls = []

        def download(url):
            calls.append(url)
            if url.endswith(".rdp"):
                return rdwebapps.FeedResponse(
                    "200", "application/x-rdp", url, b"full address:s:broker.example.com\r\n"
                )
            return rdwebapps.FeedResponse("200", "image/png", url, ICON_BYTES)

        ready = rdwebapps.materialize_resources(resources, FEED_URL, download)
        self.assertEqual(1, len(ready))
        self.assertEqual(
            "full address:s:broker.example.com\r\n", ready[0]["rdp"]
        )
        self.assertEqual(ICON_BYTES, ready[0]["icon"])
        self.assertEqual(
            [
                "https://rds.example.com/RDWeb/Feed/rdp/calc.rdp",
                "https://rds.example.com/RDWeb/Feed/rdp/calc_32x32.png",
            ],
            calls,
        )

    def test_materialize_keeps_the_feed_order(self):
        resources = [
            {
                "id": f"r{index}",
                "title": f"App {index}",
                "type": "RemoteApp",
                "rdp": None,
                "rdp_url": f"https://rds.example.com/rdp/{index}.rdp",
                "icon": None,
                "icon_url": None,
            }
            for index in range(5)
        ]

        def download(url):
            return rdwebapps.FeedResponse(
                "200", "application/x-rdp", url, b"full address:s:x\r\n"
            )

        ready = rdwebapps.materialize_resources(resources, FEED_URL, download)
        self.assertEqual(
            [f"r{index}" for index in range(5)], [r["id"] for r in ready]
        )

    def test_materialize_falls_back_to_previous_files(self):
        resources, _ = rdwebapps.parse_feed(REFERENCED_FEED)
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            (data_dir / "icons").mkdir()
            (data_dir / "old.rdp").write_text(
                "full address:s:old.example.com\n", encoding="utf-8"
            )
            (data_dir / "icons" / "old.png").write_bytes(ICON_BYTES)
            previous = {
                resources[0]["id"]: {
                    "rdp_file": "old.rdp",
                    "icon_file": "icons/old.png",
                }
            }
            with mock.patch.object(rdwebapps, "DATA_DIR", data_dir):
                ready = rdwebapps.materialize_resources(
                    resources, FEED_URL, lambda url: None, previous
                )

        self.assertEqual(1, len(ready))
        self.assertEqual("full address:s:old.example.com\n", ready[0]["rdp"])
        self.assertEqual(ICON_BYTES, ready[0]["icon"])

    def test_materialize_skips_a_resource_without_previous_files(self):
        resources, _ = rdwebapps.parse_feed(REFERENCED_FEED)
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(rdwebapps, "DATA_DIR", Path(tmp)):
                ready = rdwebapps.materialize_resources(
                    resources, FEED_URL, lambda url: None, {}
                )
        self.assertEqual([], ready)

    def test_materialize_refuses_foreign_addresses(self):
        resources = [
            {
                "id": "rid",
                "title": "Calculator",
                "type": "RemoteApp",
                "rdp": None,
                "rdp_url": "https://evil.example.com/calc.rdp",
                "icon": None,
                "icon_url": None,
            }
        ]
        calls = []
        ready = rdwebapps.materialize_resources(
            resources, FEED_URL, lambda url: calls.append(url)
        )
        self.assertEqual([], ready)
        self.assertEqual([], calls)


class DetailsTests(unittest.TestCase):
    def test_details_include_manifest_and_rdp_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            (data / "calc.rdp").write_text(RDP_TEXT, encoding="utf-8")
            resource = {
                "id": "rid",
                "slug": "calc",
                "title": "Calculator",
                "type": "RemoteApp",
                "rdp_file": "calc.rdp",
                "icon_file": "icons/calc.png",
                "desktop_file": "rdwebapps-calc.desktop",
            }
            with mock.patch.object(rdwebapps, "DATA_DIR", data):
                rows = rdwebapps.application_details(resource)

        values = dict(rows)
        self.assertEqual("Calculator", values["Title"])
        self.assertEqual("rid", values["Resource ID"])
        self.assertEqual("RemoteApp", values["Type"])
        self.assertEqual("broker.example.com:3389", values["Full address"])
        self.assertEqual("rds.example.com", values["Gateway"])
        self.assertIn("||calc", values["Program"])
        self.assertEqual("/u finance.mdb", values["Command line"])
        self.assertIn("MS Terminal Services Plugin", values["Load balance"])
        self.assertTrue(values["RDP file"].endswith("calc.rdp"))
        self.assertTrue(values["Launcher"].endswith("rdwebapps-calc.desktop"))


class ExitOutcomeTests(unittest.TestCase):
    """How a finished client is classified."""

    def client(self, text, before="earlier attempt\n"):
        tmp = tempfile.NamedTemporaryFile(
            "w", suffix=".log", delete=False, encoding="utf-8"
        )
        tmp.write(before)
        start = tmp.tell()
        tmp.write(text)
        tmp.close()
        self.addCleanup(Path(tmp.name).unlink)
        return types.SimpleNamespace(log_path=tmp.name, log_offset=start)

    def test_success_is_a_closed_session(self):
        process = self.client("")
        self.assertEqual("closed", rdwebapps.exit_outcome(process, 0))

    def test_logoff_is_a_closed_session(self):
        process = self.client(
            "[INFO] ERRINFO_LOGOFF_BY_USER (0x0000000C): user logged off\n"
        )
        self.assertEqual("closed", rdwebapps.exit_outcome(process, 12))

    def test_administrative_disconnect_is_a_closed_session(self):
        process = self.client(
            "[INFO] ERRINFO_RPC_INITIATED_DISCONNECT (0x00000001)\n"
        )
        self.assertEqual("closed", rdwebapps.exit_outcome(process, 1))

    def test_failed_connection_is_reported_as_such(self):
        process = self.client(
            "[ERROR] ConnectLayer rds.example.com:443 [15000ms] failed\n"
            "[ERROR] nego_connect: Failed to connect\n"
        )
        self.assertEqual("connection", rdwebapps.exit_outcome(process, 141))

    def test_only_this_attempt_is_read(self):
        process = self.client(
            "[INFO] ERRINFO_LOGOFF_BY_USER (0x0000000C)\n",
            before="Failed to connect\n",
        )
        self.assertEqual("closed", rdwebapps.exit_outcome(process, 12))

    def test_unexplained_failure(self):
        process = self.client("[ERROR] something else broke\n")
        self.assertEqual("failed", rdwebapps.exit_outcome(process, 1))

    def test_missing_log_is_an_unexplained_failure(self):
        process = types.SimpleNamespace(log_path="/nonexistent/x.log", log_offset=0)
        self.assertEqual("failed", rdwebapps.exit_outcome(process, 1))


class FeedLoginTests(unittest.TestCase):
    def test_login_token_is_sent_back_as_cookie(self):
        calls = []

        def fake_curl_get(feed_url, account, password, cookie=None):
            calls.append(cookie)
            if cookie is None:
                return rdwebapps.FeedResponse(
                    "200",
                    "application/x-msts-webfeed-login; charset=utf-8",
                    "https://rds.example.com/RDWeb/FeedLogin/WebFeedLogin.aspx",
                    b"ABC123\n",
                )
            return rdwebapps.FeedResponse("200", "application/xml", FEED_URL, FEED)

        with mock.patch.object(rdwebapps, "curl_get", fake_curl_get):
            response = rdwebapps.FeedSession(FEED_URL, r"EXAMPLE\alice", "secret").load()

        self.assertEqual([None, ".ASPXAUTH=ABC123"], calls)
        self.assertEqual(FEED, response.body)

    def test_refused_token_is_an_error(self):
        def fake_curl_get(feed_url, account, password, cookie=None):
            return rdwebapps.FeedResponse(
                "200",
                "application/x-msts-webfeed-login",
                "https://rds.example.com/RDWeb/FeedLogin/WebFeedLogin.aspx",
                b"ABC123",
            )

        with mock.patch.object(rdwebapps, "curl_get", fake_curl_get):
            with self.assertRaises(rdwebapps.AppError) as raised:
                rdwebapps.FeedSession(FEED_URL, "alice", "secret").load()
        self.assertIn("refused the feed login token", str(raised.exception))

    def test_missing_credentials_are_reported(self):
        def fake_curl_get(feed_url, account, password, cookie=None):
            return rdwebapps.FeedResponse("401", "text/html", feed_url, b"")

        with mock.patch.object(rdwebapps, "curl_get", fake_curl_get):
            with self.assertRaises(rdwebapps.AppError) as raised:
                rdwebapps.FeedSession(FEED_URL, "alice", "secret").load()
        self.assertIn("HTTP 401", str(raised.exception))


class RefreshTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        root = Path(self.tempdir.name)
        self.saved = {
            name: getattr(rdwebapps, name)
            for name in (
                "DATA_DIR",
                "ICONS_DIR",
                "APPLICATIONS_DIR",
                "MANIFEST_PATH",
                "MENU_PATH",
                "DESKTOP_DIRECTORY_PATH",
                "load_config",
                "lookup_password",
                "curl_get",
            )
        }
        rdwebapps.DATA_DIR = root / "data"
        rdwebapps.ICONS_DIR = rdwebapps.DATA_DIR / "icons"
        rdwebapps.APPLICATIONS_DIR = root / "applications"
        rdwebapps.MANIFEST_PATH = rdwebapps.DATA_DIR / "manifest.json"
        rdwebapps.MENU_PATH = root / "menus" / "rdwebapps.menu"
        rdwebapps.DESKTOP_DIRECTORY_PATH = root / "desktop-directories" / "rdwebapps.directory"
        self.config = {
            "feed_url": FEED_URL,
            "domain": "EXAMPLE",
            "username": "alice",
        }
        rdwebapps.load_config = lambda: self.config
        rdwebapps.lookup_password = lambda account, feed: "secret"
        self.feed = FEED
        rdwebapps.curl_get = lambda url, account, password, cookie=None: self.response(self.feed)

    def response(self, body):
        return rdwebapps.FeedResponse("200", "text/xml", FEED_URL, body)

    def tearDown(self):
        for name, value in self.saved.items():
            setattr(rdwebapps, name, value)
        self.tempdir.cleanup()

    def refresh(self):
        with contextlib.redirect_stdout(io.StringIO()):
            rdwebapps.cmd_refresh(argparse.Namespace())

    def manifest(self):
        return json.loads(rdwebapps.MANIFEST_PATH.read_text(encoding="utf-8"))

    def test_refresh_writes_launchers(self):
        self.refresh()

        manifest = self.manifest()
        self.assertEqual(["comptabilite", "calculator"], [r["slug"] for r in manifest["resources"]])
        self.assertTrue((rdwebapps.DATA_DIR / "comptabilite.rdp").exists())
        self.assertEqual(ICON_BYTES, (rdwebapps.ICONS_DIR / "comptabilite.png").read_bytes())
        self.assertFalse((rdwebapps.ICONS_DIR / "calculator.png").exists())

        desktop = (rdwebapps.APPLICATIONS_DIR / "rdwebapps-comptabilite.desktop").read_text(
            encoding="utf-8"
        )
        self.assertIn("Name=Comptabilit\u00e9", desktop)
        self.assertIn(f"Icon={rdwebapps.ICONS_DIR / 'comptabilite.png'}", desktop)
        self.assertIn(" launch comptabilite", desktop)
        self.assertIn("StartupWMClass=rdwebapps-comptabilite", desktop)
        self.assertIn("X-RDWebApps-ResourceId=res-1", desktop)

    def test_refresh_keeps_slug_and_purges_missing_apps(self):
        self.refresh()
        (rdwebapps.APPLICATIONS_DIR / "rdwebapps-ghost.desktop").write_text(
            "[Desktop Entry]\n", encoding="utf-8"
        )
        (rdwebapps.APPLICATIONS_DIR / "other-app.desktop").write_text(
            "[Desktop Entry]\n", encoding="utf-8"
        )

        self.feed = make_feed(
            make_app("res-1", "Accounting", "acc", ICON),
            extra=DESKTOP_RESOURCE,
        )
        self.refresh()

        manifest = self.manifest()
        self.assertEqual(["comptabilite"], [r["slug"] for r in manifest["resources"]])
        self.assertEqual("Accounting", manifest["resources"][0]["title"])
        self.assertIn(
            "Name=Accounting",
            (rdwebapps.APPLICATIONS_DIR / "rdwebapps-comptabilite.desktop").read_text(
                encoding="utf-8"
            ),
        )
        self.assertFalse((rdwebapps.DATA_DIR / "calculator.rdp").exists())
        self.assertFalse((rdwebapps.APPLICATIONS_DIR / "rdwebapps-calculator.desktop").exists())
        self.assertFalse((rdwebapps.APPLICATIONS_DIR / "rdwebapps-ghost.desktop").exists())
        self.assertTrue((rdwebapps.APPLICATIONS_DIR / "other-app.desktop").exists())

    def test_default_category_menu(self):
        self.refresh()
        menu = rdwebapps.MENU_PATH.read_text(encoding="utf-8")
        self.assertIn("<Name>RDWebApps</Name>", menu)
        self.assertIn("<Directory>rdwebapps.directory</Directory>", menu)
        self.assertIn("<Category>RDWebApps</Category>", menu)
        directory = rdwebapps.DESKTOP_DIRECTORY_PATH.read_text(encoding="utf-8")
        self.assertIn("Name=RemoteApps", directory)
        self.assertIn("Icon=rdwebapps", directory)
        desktop = (rdwebapps.APPLICATIONS_DIR / "rdwebapps-comptabilite.desktop").read_text(
            encoding="utf-8"
        )
        self.assertIn("Categories=RDWebApps;", desktop)

    def test_category_name_comes_from_config(self):
        self.config["category"] = "Applications distantes"
        self.refresh()
        directory = rdwebapps.DESKTOP_DIRECTORY_PATH.read_text(encoding="utf-8")
        self.assertIn("Name=Applications distantes", directory)

    def test_empty_category_falls_back_to_network(self):
        self.refresh()
        self.config["category"] = ""
        self.refresh()
        self.assertFalse(rdwebapps.MENU_PATH.exists())
        self.assertFalse(rdwebapps.DESKTOP_DIRECTORY_PATH.exists())
        desktop = (rdwebapps.APPLICATIONS_DIR / "rdwebapps-comptabilite.desktop").read_text(
            encoding="utf-8"
        )
        self.assertIn("Categories=Network;", desktop)

    def test_refresh_returns_counts(self):
        with contextlib.redirect_stdout(io.StringIO()):
            result = rdwebapps.refresh()
        self.assertEqual(2, result.applications)
        self.assertEqual(1, result.icons)
        self.assertEqual(1, result.skipped)
        self.assertEqual("rds.example.com", result.host)

    def test_refresh_removes_icon_when_the_feed_drops_it(self):
        self.refresh()
        self.feed = make_feed(make_app("res-1", "Comptabilit\u00e9", "acc"))
        self.refresh()

        self.assertFalse((rdwebapps.ICONS_DIR / "comptabilite.png").exists())
        desktop = (rdwebapps.APPLICATIONS_DIR / "rdwebapps-comptabilite.desktop").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("Icon=", desktop)

    def test_empty_feed_leaves_the_previous_state_untouched(self):
        self.refresh()
        before = rdwebapps.MANIFEST_PATH.read_text(encoding="utf-8")
        self.feed = make_feed()
        with self.assertRaises(rdwebapps.AppError):
            self.refresh()
        self.assertEqual(before, rdwebapps.MANIFEST_PATH.read_text(encoding="utf-8"))

    def test_refresh_reports_the_response_when_it_is_not_xml(self):
        self.feed = b"Access denied"
        with self.assertRaises(rdwebapps.AppError) as raised:
            self.refresh()
        message = str(raised.exception)
        self.assertIn("not XML", message)
        self.assertIn("text/xml", message)
        self.assertIn("Access denied", message)

    def test_list_prints_manifest(self):
        self.refresh()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            rdwebapps.cmd_list(argparse.Namespace())
        self.assertEqual(
            "calculator    Calculator\ncomptabilite  Comptabilit\u00e9\n",
            output.getvalue(),
        )


RDP_TEXT = """full address:s:broker.example.com
server port:i:3389
gatewayhostname:s:rds.example.com
gatewayusagemethod:i:2
remoteapplicationmode:i:1
remoteapplicationprogram:s:||calc (1)
remoteapplicationcmdline:s:/u finance.mdb
remoteapplicationname:s:Calculator
loadbalanceinfo:s:tsv://MS Terminal Services Plugin.1.Example
alternate shell:s:||calc (1)
redirectclipboard:i:1
redirectprinters:i:1
redirectdrives:i:1
drivestoredirect:s:*
"""


class LaunchArgumentTests(unittest.TestCase):
    def test_parse_rdp(self):
        values = rdwebapps.parse_rdp(RDP_TEXT)
        self.assertEqual("broker.example.com", values["full address"])
        self.assertEqual("2", values["gatewayusagemethod"])
        self.assertEqual("tsv://MS Terminal Services Plugin.1.Example", values["loadbalanceinfo"])
        self.assertEqual("/u finance.mdb", values["remoteapplicationcmdline"])

    def test_build_launch_args(self):
        values = rdwebapps.parse_rdp(RDP_TEXT)
        args = rdwebapps.build_launch_args(values, "EXAMPLE", "alice", "secret")
        self.assertEqual(
            [
                "/v:broker.example.com:3389",
                "/u:EXAMPLE\\alice",
                "/p:secret",
                "/gateway:g:rds.example.com,u:alice,d:EXAMPLE,p:secret,usage-method:1",
                "/app:program:||calc (1),cmd:/u finance.mdb,name:Calculator",
                "/load-balance-info:tsv://MS Terminal Services Plugin.1.Example",
                "+clipboard",
                "/cert:tofu",
            ],
            args,
        )

    def test_redirections_come_from_the_configuration(self):
        values = {"full address": "broker.example.com"}
        redirections = rdwebapps.Redirections(
            clipboard=False, printer="/printer", directory=Path("/tmp")
        )
        args = rdwebapps.build_launch_args(
            values, "", "alice", "secret", redirections
        )
        self.assertIn("-clipboard", args)
        self.assertIn("/printer", args)
        self.assertIn("/drive:shared,/tmp", args)

    def test_gateway_password_with_comma_is_escaped(self):
        values = rdwebapps.parse_rdp(RDP_TEXT)
        args = rdwebapps.build_launch_args(values, "EXAMPLE", "alice", 'a,b"c')
        gateway = [arg for arg in args if arg.startswith("/gateway:")][0]
        self.assertIn('p:a\\,b\\"c', gateway)

    def test_no_gateway(self):
        values = {
            "full address": "broker.example.com",
            "remoteapplicationprogram": "||calc",
            "remoteapplicationname": "Calculator",
        }
        args = rdwebapps.build_launch_args(values, "", "alice", "secret")
        self.assertFalse(any(arg.startswith("/gateway:") for arg in args))
        self.assertIn("/app:program:||calc,name:Calculator", args)

    def test_explicit_gateway_usage_is_kept(self):
        for method in ("1", "0"):
            values = rdwebapps.parse_rdp(
                RDP_TEXT.replace("gatewayusagemethod:i:2", f"gatewayusagemethod:i:{method}")
            )
            args = rdwebapps.build_launch_args(values, "EXAMPLE", "alice", "secret")
            gateway = [arg for arg in args if arg.startswith("/gateway:")][0]
            self.assertIn(f"usage-method:{method}", gateway)

    def test_remoteapp_without_program_is_an_error(self):
        values = {"full address": "broker.example.com", "remoteapplicationmode": "1"}
        with self.assertRaises(rdwebapps.AppError):
            rdwebapps.build_launch_args(values, "", "alice", "secret")


class FakeStdin:
    def __init__(self):
        self.written = ""
        self.closed = False

    def write(self, data):
        self.written += data

    def close(self):
        self.closed = True


class LaunchTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        root = Path(self.tempdir.name)
        self.saved = {
            name: getattr(rdwebapps, name)
            for name in (
                "DATA_DIR",
                "MANIFEST_PATH",
                "load_config",
                "lookup_password",
                "find_rdp_client",
            )
        }
        rdwebapps.DATA_DIR = root / "data"
        rdwebapps.MANIFEST_PATH = rdwebapps.DATA_DIR / "manifest.json"
        rdwebapps.DATA_DIR.mkdir(parents=True)
        (rdwebapps.DATA_DIR / "calculator.rdp").write_text(RDP_TEXT, encoding="utf-8")
        rdwebapps.MANIFEST_PATH.write_text(
            json.dumps(
                {
                    "feed_url": FEED_URL,
                    "resources": [
                        {
                            "id": "rid",
                            "slug": "calculator",
                            "title": "Calculator",
                            "rdp_file": "calculator.rdp",
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        rdwebapps.load_config = lambda: {
            "feed_url": FEED_URL,
            "domain": "EXAMPLE",
            "username": "alice",
        }
        rdwebapps.lookup_password = lambda account, feed: "secret"
        rdwebapps.find_rdp_client = lambda: "/usr/bin/xfreerdp3"
        self.spawned = {}

        def fake_popen(command, **kwargs):
            self.spawned["command"] = command
            self.spawned["kwargs"] = kwargs
            self.spawned["stdin"] = FakeStdin()
            return types.SimpleNamespace(
                stdin=self.spawned["stdin"], pid=4242, wait=lambda timeout=None: 0
            )

        self.popen = mock.patch.object(rdwebapps.subprocess, "Popen", fake_popen)
        self.popen.start()
        self.display = mock.patch.dict("os.environ", {"DISPLAY": ":0"})
        self.display.start()

    def tearDown(self):
        self.display.stop()
        self.popen.stop()
        for name, value in self.saved.items():
            setattr(rdwebapps, name, value)
        self.tempdir.cleanup()

    def test_launch_passes_arguments_through_stdin(self):
        rdwebapps.cmd_launch(argparse.Namespace(slug="calculator"))
        self.assertEqual(
            ["/usr/bin/xfreerdp3", "/args-from:stdin"], self.spawned["command"]
        )
        self.assertTrue(self.spawned["kwargs"]["start_new_session"])
        written = self.spawned["stdin"].written.splitlines()
        self.assertIn("/p:secret", written)
        self.assertIn("/u:EXAMPLE\\alice", written)
        self.assertIn("/cert:tofu", written)
        self.assertTrue(any(line.startswith("/app:") for line in written))
        self.assertIn("/wm-class:rdwebapps-calculator", written)
        self.assertTrue(self.spawned["stdin"].closed)

    def test_launch_returns_the_client_process(self):
        process = rdwebapps.launch("calculator")
        self.assertIsNotNone(process)
        self.assertIs(process.stdin, self.spawned["stdin"])

    def test_launch_writes_a_log(self):
        process = rdwebapps.launch("calculator")
        path = rdwebapps.DATA_DIR / rdwebapps.LAUNCH_LOG_NAME
        self.assertTrue(path.is_file())
        text = path.read_text(encoding="utf-8")
        self.assertIn("launch calculator: requested", text)
        self.assertIn("launch calculator: start", text)
        self.assertEqual(str(path), process.log_path)
        self.assertIsInstance(process.log_offset, int)

    def test_launch_log_rotates(self):
        path = rdwebapps.DATA_DIR / rdwebapps.LAUNCH_LOG_NAME
        path.write_text(
            "x" * (rdwebapps.LAUNCH_LOG_MAX_BYTES + 1), encoding="utf-8"
        )
        log = rdwebapps.open_launch_log()
        self.assertIsNotNone(log)
        log.write("hello\n")
        log.close()
        self.assertTrue(path.with_name(path.name + ".1").is_file())
        self.assertEqual("hello\n", path.read_text(encoding="utf-8"))

    def test_launch_unknown_application(self):
        with self.assertRaises(rdwebapps.AppError) as raised:
            rdwebapps.cmd_launch(argparse.Namespace(slug="missing"))
        self.assertIn("unknown application", str(raised.exception))

    def test_launch_without_display(self):
        with mock.patch.dict("os.environ", {}, clear=True):
            with self.assertRaises(rdwebapps.AppError) as raised:
                rdwebapps.cmd_launch(argparse.Namespace(slug="calculator"))
        self.assertIn("no X display", str(raised.exception))


class StoreLoginTests(unittest.TestCase):
    def test_store_login_keeps_other_configuration_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "config.json"
            config_path.write_text(
                json.dumps({"category": "RemoteApps"}), encoding="utf-8"
            )
            with (
                mock.patch.object(rdwebapps, "CONFIG_PATH", config_path),
                mock.patch.object(rdwebapps, "store_password"),
                mock.patch.object(rdwebapps, "lookup_password", return_value="secret"),
            ):
                rdwebapps.store_login(FEED_URL, "EXAMPLE", "alice", "secret")

            config = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual("RemoteApps", config["category"])
            self.assertEqual(FEED_URL, config["feed_url"])
            self.assertEqual("EXAMPLE", config["domain"])
            self.assertEqual("alice", config["username"])


class SaveAccountTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.config_path = Path(self.tempdir.name) / "config.json"
        self.config_path.write_text(
            json.dumps({"category": "RemoteApps"}), encoding="utf-8"
        )
        self.patches = [
            mock.patch.object(rdwebapps, "CONFIG_PATH", self.config_path),
            mock.patch.object(rdwebapps, "store_password"),
            mock.patch.object(rdwebapps, "lookup_password", return_value="stored"),
        ]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        for patch in reversed(self.patches):
            patch.stop()
        self.tempdir.cleanup()

    def config(self):
        return json.loads(self.config_path.read_text(encoding="utf-8"))

    def test_password_is_stored_and_config_written(self):
        with (
            mock.patch.object(rdwebapps, "store_password") as store,
            mock.patch.object(rdwebapps, "lookup_password", return_value="pw"),
        ):
            rdwebapps.save_account_config("rds.example.com", r"EXAMPLE\alice", "", "pw")
        store.assert_called_once_with("pw", r"EXAMPLE\alice")
        self.assertEqual(FEED_URL, self.config()["feed_url"])
        self.assertEqual("RemoteApps", self.config()["category"])

    def test_missing_password_keeps_the_config(self):
        with mock.patch.object(rdwebapps, "lookup_password", return_value=None):
            with self.assertRaises(rdwebapps.AppError):
                rdwebapps.save_account_config("rds.example.com", r"EXAMPLE\alice", "", "")
        self.assertEqual({"category": "RemoteApps"}, self.config())

    def test_empty_password_keeps_the_stored_secret(self):
        with mock.patch.object(rdwebapps, "store_password") as store:
            rdwebapps.save_account_config(
                "https://other.example.com", r"EXAMPLE\alice", "", ""
            )
        store.assert_not_called()
        self.assertEqual(
            "https://other.example.com/RDWeb/Feed/webfeed.aspx",
            self.config()["feed_url"],
        )

    def test_redirections_are_saved(self):
        redirections = {
            "clipboard": False,
            "printers": "none",
            "printer_name": "",
            "directory": None,
        }
        rdwebapps.save_account_config(
            "rds.example.com", r"EXAMPLE\alice", "", "", redirections
        )
        self.assertEqual(redirections, self.config()["redirections"])

class KeyringMigrationTests(unittest.TestCase):
    def test_legacy_entry_is_migrated(self):
        calls = []

        class Result:
            def __init__(self, returncode, stdout=""):
                self.returncode = returncode
                self.stdout = stdout
                self.stderr = ""

        def fake_secret_tool(*args, secret=None):
            calls.append((args, secret))
            if args[0] == "lookup" and "account" in args:
                return Result(0, "old-secret\n")
            if args[0] == "lookup":
                return Result(0, "old-secret\n")
            return Result(0)

        with mock.patch.object(rdwebapps, "secret_tool", side_effect=fake_secret_tool):
            secret = rdwebapps.lookup_password(r"EXAMPLE\alice", FEED_URL)

        self.assertEqual("old-secret", secret)
        self.assertTrue(any(a[0] == "store" and s == "old-secret" for a, s in calls))
        self.assertTrue(any(a[0] == "clear" for a, _s in calls))

    def test_single_entry_is_used_first(self):
        calls = []

        class Result:
            def __init__(self, returncode, stdout=""):
                self.returncode = returncode
                self.stdout = stdout
                self.stderr = ""

        def fake_secret_tool(*args, secret=None):
            calls.append(args)
            if args[0] == "lookup" and "account" in args:
                return Result(1)
            return Result(0, "current\n")

        with mock.patch.object(rdwebapps, "secret_tool", side_effect=fake_secret_tool):
            self.assertEqual(
                "current", rdwebapps.lookup_password(r"EXAMPLE\alice", FEED_URL)
            )

        self.assertEqual(2, len(calls))
        self.assertNotIn("store", [c[0] for c in calls])


class RedirectionTests(unittest.TestCase):
    def test_defaults(self):
        redirect = rdwebapps.load_redirections({})
        self.assertTrue(redirect.clipboard)
        self.assertIsNone(redirect.printer)
        self.assertIsNone(redirect.directory)

    def test_clipboard_and_unknown_values(self):
        redirect = rdwebapps.load_redirections(
            {"redirections": {"clipboard": False, "printers": "bogus"}}
        )
        self.assertFalse(redirect.clipboard)
        self.assertIsNone(redirect.printer)

    def test_all_printers(self):
        redirect = rdwebapps.load_redirections(
            {"redirections": {"printers": "all"}}
        )
        self.assertEqual("/printer", redirect.printer)

    def test_default_printer_resolution(self):
        with mock.patch.object(rdwebapps, "default_printer", return_value="HP"):
            redirect = rdwebapps.load_redirections(
                {"redirections": {"printers": "default"}}
            )
        self.assertEqual("/printer:HP", redirect.printer)

        with mock.patch.object(rdwebapps, "default_printer", return_value=None):
            redirect = rdwebapps.load_redirections(
                {"redirections": {"printers": "default"}}
            )
        self.assertIsNone(redirect.printer)

    def test_custom_printer(self):
        with mock.patch.object(rdwebapps, "printer_exists", return_value=True):
            redirect = rdwebapps.load_redirections(
                {
                    "redirections": {
                        "printers": "custom",
                        "printer_name": "HP_Color",
                    }
                }
            )
        self.assertEqual("/printer:HP_Color", redirect.printer)

        with mock.patch.object(rdwebapps, "printer_exists", return_value=False):
            redirect = rdwebapps.load_redirections(
                {
                    "redirections": {
                        "printers": "custom",
                        "printer_name": "HP_Color",
                    }
                }
            )
        self.assertIsNone(redirect.printer)

    def test_custom_printer_needs_a_valid_name(self):
        for name in ["", "a,b", "a b"]:
            redirect = rdwebapps.load_redirections(
                {"redirections": {"printers": "custom", "printer_name": name}}
            )
            self.assertIsNone(redirect.printer, name)

    def test_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            redirect = rdwebapps.load_redirections(
                {"redirections": {"directory": tmp}}
            )
            self.assertEqual(Path(tmp), redirect.directory)

        for value in ["relative/path", "/does/not/exist/rdwebapps-test"]:
            with self.assertRaises(rdwebapps.AppError, msg=value):
                rdwebapps.load_redirections(
                    {"redirections": {"directory": value}}
                )


class GeneratePasswordTests(unittest.TestCase):
    def test_defaults_length_and_categories(self):
        password = rdwebapps.generate_password(
            rdwebapps.PASSWORD_DEFAULT_LENGTH, True, True, True, False
        )
        self.assertEqual(rdwebapps.PASSWORD_DEFAULT_LENGTH, len(password))
        self.assertEqual(
            rdwebapps.PASSWORD_DEFAULT_LENGTH,
            20,
        )
        self.assertTrue(any(c in rdwebapps.PASSWORD_LOWERCASE for c in password))
        self.assertTrue(any(c in rdwebapps.PASSWORD_UPPERCASE for c in password))
        self.assertTrue(any(c in rdwebapps.PASSWORD_DIGITS for c in password))
        self.assertFalse(any(c in rdwebapps.PASSWORD_SYMBOLS for c in password))

    def test_bounds_are_inclusive(self):
        for length in (rdwebapps.PASSWORD_MIN_LENGTH, rdwebapps.PASSWORD_MAX_LENGTH):
            password = rdwebapps.generate_password(length, True, True, True, True)
            self.assertEqual(length, len(password))

    def test_at_least_one_character_per_selected_category(self):
        password = rdwebapps.generate_password(12, True, False, True, False)
        self.assertEqual(12, len(password))
        allowed = rdwebapps.PASSWORD_LOWERCASE + rdwebapps.PASSWORD_DIGITS
        self.assertTrue(set(password) <= set(allowed))
        self.assertTrue(any(c in rdwebapps.PASSWORD_LOWERCASE for c in password))
        self.assertTrue(any(c in rdwebapps.PASSWORD_DIGITS for c in password))

    def test_symbols_only(self):
        password = rdwebapps.generate_password(8, False, False, False, True)
        self.assertTrue(all(c in rdwebapps.PASSWORD_SYMBOLS for c in password))
        for forbidden in ' "\'\\':
            self.assertNotIn(forbidden, rdwebapps.PASSWORD_SYMBOLS)

    def test_no_category_rejected(self):
        with self.assertRaises(rdwebapps.AppError):
            rdwebapps.generate_password(20, False, False, False, False)

    def test_invalid_length_rejected(self):
        for length in (7, 65, -1, 20.0, "20", True, None):
            with self.subTest(length=length), self.assertRaises(rdwebapps.AppError):
                rdwebapps.generate_password(length, True, True, True, True)

    def test_non_boolean_category_rejected(self):
        with self.assertRaises(rdwebapps.AppError):
            rdwebapps.generate_password(20, 1, True, True, True)

    def test_length_shorter_than_categories_rejected(self):
        with self.assertRaises(rdwebapps.AppError):
            rdwebapps.generate_password(2, True, True, True, False)

    def test_generated_passwords_differ(self):
        first = rdwebapps.generate_password(20, True, True, True, False)
        second = rdwebapps.generate_password(20, True, True, True, False)
        self.assertNotEqual(first, second)


class PasswordPageTests(unittest.TestCase):
    def test_password_page_url(self):
        self.assertEqual(
            "https://rds.example.com/RDWeb/Pages/en-US/password.aspx",
            rdwebapps.password_page_url(FEED_URL),
        )
        self.assertEqual(
            "https://rds.example.com/RDWeb/Pages/en-US/password.aspx",
            rdwebapps.password_page_url("rds.example.com"),
        )

    def test_non_standard_portal_rejected(self):
        with self.assertRaises(rdwebapps.AppError):
            rdwebapps.password_page_url(
                "https://rds.example.com/custom/webfeed.aspx"
            )


def password_page(*visible_rows):
    rows = ['<tr id="tr1" style="display:none">ok</tr>']
    for ident in visible_rows:
        rows.append(
            f'<tr id="{ident}" style="display:">'
            f'<span class="wrng">message {ident}</span></tr>'
        )
    return ("<html><table>" + "".join(rows) + "</table></html>").encode("utf-8")


class FakeHttpResponse:
    def __init__(self, status, headers, body):
        self.status = status
        self.headers = headers
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def read(self):
        return self.body


class FakeOpener:
    def __init__(self, outcome):
        self.outcome = outcome

    def open(self, request, timeout=None):
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


class HttpRequestTests(unittest.TestCase):
    def test_returns_status_location_and_body(self):
        response = FakeHttpResponse(200, {"Location": ""}, b"body")
        with mock.patch.object(
            rdwebapps.urllib.request, "build_opener", return_value=FakeOpener(response)
        ):
            result = rdwebapps.http_request(
                rdwebapps.urllib.request.Request("https://rds.example.com/")
            )
        self.assertEqual((200, "", b"body"), result)

    def test_redirect_is_returned_not_followed(self):
        error = rdwebapps.urllib.error.HTTPError(
            "https://rds.example.com/password.aspx",
            302,
            "Found",
            {"Location": "password.aspx?Error=FailedLogon"},
            io.BytesIO(b""),
        )
        with mock.patch.object(
            rdwebapps.urllib.request, "build_opener", return_value=FakeOpener(error)
        ):
            status, location, body = rdwebapps.http_request(
                rdwebapps.urllib.request.Request("https://rds.example.com/")
            )
        self.assertEqual(302, status)
        self.assertEqual("password.aspx?Error=FailedLogon", location)
        self.assertEqual(b"", body)

    def test_network_failure_is_an_app_error(self):
        error = rdwebapps.urllib.error.URLError("timed out")
        with mock.patch.object(
            rdwebapps.urllib.request, "build_opener", return_value=FakeOpener(error)
        ):
            with self.assertRaises(rdwebapps.AppError):
                rdwebapps.http_request(
                    rdwebapps.urllib.request.Request("https://rds.example.com/")
                )


class ChangePasswordOnServerTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.patch = mock.patch.object(
            rdwebapps, "DATA_DIR", Path(self.tempdir.name)
        )
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tempdir.cleanup()

    def log_text(self):
        return (Path(self.tempdir.name) / "password.log").read_text(encoding="utf-8")

    def call(self, *responses, current="old-secret", new="new-secret"):
        with mock.patch.object(
            rdwebapps, "http_request", side_effect=list(responses)
        ) as request:
            rdwebapps.change_password_on_server(
                FEED_URL, r"EXAMPLE\alice", current, new
            )
        return request

    def test_post_sends_the_form_and_accepts_visible_success(self):
        request = self.call((200, "", password_page("tr1")))
        self.assertEqual(1, request.call_count)
        sent = request.call_args.args[0]
        self.assertEqual(
            "https://rds.example.com/RDWeb/Pages/en-US/password.aspx",
            sent.full_url,
        )
        self.assertEqual("POST", sent.get_method())
        self.assertEqual(
            {
                "DomainUserName": [r"EXAMPLE\alice"],
                "UserPass": ["old-secret"],
                "NewUserPass": ["new-secret"],
                "ConfirmNewUserPass": ["new-secret"],
            },
            rdwebapps.urllib.parse.parse_qs(sent.data.decode("utf-8")),
        )
        self.assertNotIn("secret", sent.full_url)

    def test_redirect_with_success_query_is_success(self):
        request = self.call((302, "password.aspx?Error=PasswordSuccess", b""))
        self.assertEqual(1, request.call_count)

    def test_redirect_with_error_query_is_reported(self):
        with self.assertRaises(rdwebapps.AppError) as caught:
            self.call((302, "password.aspx?Error=FailedLogon", b""))
        self.assertIn("current password", str(caught.exception))

    def test_unknown_error_query_is_reported(self):
        with self.assertRaises(rdwebapps.AppError) as caught:
            self.call((302, "password.aspx?Error=NewCode", b""))
        self.assertIn("NewCode", str(caught.exception))

    def test_redirect_without_error_fetches_the_page(self):
        request = self.call(
            (302, "password.aspx", b""),
            (200, "", password_page("tr1")),
        )
        self.assertEqual(2, request.call_count)
        self.assertEqual("GET", request.call_args_list[1].args[0].get_method())

    def test_redirect_to_another_host_is_refused(self):
        with self.assertRaises(rdwebapps.AppError):
            self.call((302, "https://evil.example.com/password.aspx", b""))
        with mock.patch.object(rdwebapps, "http_request") as request:
            request.return_value = (
                302,
                "https://evil.example.com/password.aspx",
                b"",
            )
            with self.assertRaises(rdwebapps.AppError):
                rdwebapps.change_password_on_server(
                    FEED_URL, r"EXAMPLE\alice", "old", "new"
                )
            self.assertEqual(1, request.call_count)

    def test_visible_error_rows_are_reported(self):
        for row, expected in (
            ("tr2", "empty"),
            ("tr3", "do not match"),
            ("tr4", "does not allow"),
            ("tr5", "domain requirements"),
            ("trErrorIncorrectCredentials", "current password"),
        ):
            with self.subTest(row=row), self.assertRaises(rdwebapps.AppError) as caught:
                self.call((200, "", password_page(row)))
            self.assertIn(expected, str(caught.exception))

    def test_unexpected_page_is_an_error(self):
        with self.assertRaises(rdwebapps.AppError):
            self.call((200, "", b"<html><body>hello</body></html>"))

    def test_http_error_is_reported(self):
        with self.assertRaises(rdwebapps.AppError) as caught:
            self.call((500, "", b""))
        self.assertIn("HTTP 500", str(caught.exception))

    def test_log_records_metadata_and_response_without_passwords(self):
        with self.assertRaises(rdwebapps.AppError):
            self.call((200, "", password_page("tr5")))
        log = self.log_text()
        self.assertNotIn("old-secret", log)
        self.assertNotIn("new-secret", log)
        self.assertIn("length=10", log)
        self.assertIn("classes=2", log)
        self.assertIn("lowercase=9", log)
        self.assertIn("symbols=1", log)
        self.assertIn("POST answered 200", log)
        self.assertIn("tr5=", log)
        self.assertIn("message tr5", log)

    def test_log_records_success_and_redirect_error(self):
        self.call((200, "", password_page("tr1")))
        self.assertIn("password change succeeded", self.log_text())
        with self.assertRaises(rdwebapps.AppError):
            self.call((302, "password.aspx?Error=FailedLogon", b""))
        log = self.log_text()
        self.assertIn("Error=FailedLogon", log)
        self.assertNotIn("secret", log)

    def test_password_profile_counts_categories(self):
        profile = rdwebapps.password_profile("Abcdef12!?")
        self.assertEqual(
            "length=10 classes=4 lowercase=5 uppercase=1 digits=2 symbols=2",
            profile,
        )

    def test_empty_passwords_do_not_send_anything(self):
        with mock.patch.object(rdwebapps, "http_request") as request:
            with self.assertRaises(rdwebapps.AppError):
                rdwebapps.change_password_on_server(FEED_URL, r"EXAMPLE\alice", "", "new")
            with self.assertRaises(rdwebapps.AppError):
                rdwebapps.change_password_on_server(FEED_URL, r"EXAMPLE\alice", "old", "")
        request.assert_not_called()


class ChangeAccountPasswordTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.config_path = Path(self.tempdir.name) / "config.json"
        self.config_path.write_text(
            json.dumps(
                {
                    "feed_url": FEED_URL,
                    "domain": "EXAMPLE",
                    "username": "alice",
                }
            ),
            encoding="utf-8",
        )
        self.patches = [
            mock.patch.object(rdwebapps, "CONFIG_PATH", self.config_path),
            mock.patch.object(
                rdwebapps, "DATA_DIR", Path(self.tempdir.name) / "data"
            ),
        ]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        for patch in reversed(self.patches):
            patch.stop()
        self.tempdir.cleanup()

    def test_success_changes_on_server_then_stores_new_password(self):
        stored = {"value": "old-secret"}
        calls = []

        def lookup(account="", feed_url=""):
            return stored["value"]

        def store(password, account=""):
            calls.append((password, account))
            stored["value"] = password

        with (
            mock.patch.object(rdwebapps, "lookup_password", side_effect=lookup),
            mock.patch.object(rdwebapps, "store_password", side_effect=store),
            mock.patch.object(
                rdwebapps, "change_password_on_server"
            ) as change,
        ):
            account = rdwebapps.change_account_password("new-secret")

        self.assertEqual(r"EXAMPLE\alice", account)
        change.assert_called_once_with(
            FEED_URL, r"EXAMPLE\alice", "old-secret", "new-secret"
        )
        self.assertEqual([("new-secret", r"EXAMPLE\alice")], calls)
        log = (Path(self.tempdir.name) / "data" / "password.log").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("secret", log)
        self.assertIn("keyring updated", log)

    def test_server_failure_keeps_the_stored_password(self):
        with (
            mock.patch.object(rdwebapps, "lookup_password", return_value="old-secret"),
            mock.patch.object(rdwebapps, "store_password") as store,
            mock.patch.object(
                rdwebapps,
                "change_password_on_server",
                side_effect=rdwebapps.AppError("refused"),
            ),
        ):
            with self.assertRaises(rdwebapps.AppError):
                rdwebapps.change_account_password("new-secret")
        store.assert_not_called()

    def test_missing_stored_password_does_not_call_the_server(self):
        with (
            mock.patch.object(rdwebapps, "lookup_password", return_value=None),
            mock.patch.object(rdwebapps, "store_password") as store,
            mock.patch.object(rdwebapps, "change_password_on_server") as change,
        ):
            with self.assertRaises(rdwebapps.AppError):
                rdwebapps.change_account_password("new-secret")
        change.assert_not_called()
        store.assert_not_called()

    def test_keyring_read_back_is_checked(self):
        with (
            mock.patch.object(rdwebapps, "lookup_password", return_value="old-secret"),
            mock.patch.object(rdwebapps, "store_password"),
            mock.patch.object(rdwebapps, "change_password_on_server"),
        ):
            with self.assertRaises(rdwebapps.AppError):
                rdwebapps.change_account_password("new-secret")


class ChangePasswordCliTests(unittest.TestCase):
    def test_parser_accepts_change_password(self):
        args = rdwebapps.build_parser().parse_args(["change-password"])
        self.assertIs(rdwebapps.cmd_change_password, args.func)
        self.assertFalse(args.password_stdin)

        args = rdwebapps.build_parser().parse_args(
            ["change-password", "--password-stdin"]
        )
        self.assertTrue(args.password_stdin)

    def test_read_new_password_from_stdin(self):
        with mock.patch.object(rdwebapps.sys, "stdin", io.StringIO("secret\n")):
            self.assertEqual("secret", rdwebapps.read_new_password(True))

    def test_read_new_password_from_stdin_rejects_empty(self):
        for text in ("", "\n"):
            with self.subTest(text=text):
                with mock.patch.object(
                    rdwebapps.sys, "stdin", io.StringIO(text)
                ), self.assertRaises(rdwebapps.AppError):
                    rdwebapps.read_new_password(True)

    def test_terminal_prompts_twice_and_compares(self):
        fake_stdin = mock.Mock()
        fake_stdin.isatty.return_value = True
        with (
            mock.patch.object(rdwebapps.sys, "stdin", fake_stdin),
            mock.patch.object(
                rdwebapps.getpass, "getpass", side_effect=["secret", "secret"]
            ),
        ):
            self.assertEqual("secret", rdwebapps.read_new_password(False))
        with (
            mock.patch.object(rdwebapps.sys, "stdin", fake_stdin),
            mock.patch.object(
                rdwebapps.getpass, "getpass", side_effect=["secret", "other"]
            ),
            self.assertRaises(rdwebapps.AppError),
        ):
            rdwebapps.read_new_password(False)

    def test_cmd_change_password_uses_stdin_and_reports_account(self):
        args = argparse.Namespace(password_stdin=True)
        stream = io.StringIO()
        with (
            mock.patch.object(rdwebapps.sys, "stdin", io.StringIO("new-secret\n")),
            mock.patch.object(
                rdwebapps, "change_account_password", return_value=r"EXAMPLE\alice"
            ) as change,
            contextlib.redirect_stdout(stream),
        ):
            rdwebapps.cmd_change_password(args)
        change.assert_called_once_with("new-secret")
        self.assertIn(r"EXAMPLE\alice", stream.getvalue())
        self.assertNotIn("new-secret", stream.getvalue())


class DesktopDirectoryTests(unittest.TestCase):
    def test_uses_xdg_user_dir(self):
        result = types.SimpleNamespace(
            returncode=0, stdout="/home/alice/Bureau\n", stderr=""
        )
        with mock.patch.object(
            rdwebapps.subprocess, "run", return_value=result
        ) as run:
            self.assertEqual(
                Path("/home/alice/Bureau"), rdwebapps.desktop_directory()
            )
        self.assertEqual(["xdg-user-dir", "DESKTOP"], run.call_args.args[0])

    def test_fallback_when_xdg_user_dir_fails(self):
        result = types.SimpleNamespace(returncode=1, stdout="", stderr="")
        with mock.patch.object(rdwebapps.subprocess, "run", return_value=result):
            self.assertEqual(
                Path.home() / "Desktop", rdwebapps.desktop_directory()
            )

    def test_fallback_when_xdg_user_dir_is_missing(self):
        with mock.patch.object(
            rdwebapps.subprocess, "run", side_effect=FileNotFoundError()
        ):
            self.assertEqual(
                Path.home() / "Desktop", rdwebapps.desktop_directory()
            )


class TrustDesktopFileTests(unittest.TestCase):
    def test_runs_gio_set(self):
        result = types.SimpleNamespace(returncode=0, stdout="", stderr="")
        with mock.patch.object(
            rdwebapps.subprocess, "run", return_value=result
        ) as run:
            rdwebapps.trust_desktop_file(Path("/tmp/a.desktop"))
        run.assert_called_once_with(
            ["gio", "set", "/tmp/a.desktop", "metadata::trusted", "true"],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_failure_warns_without_raising(self):
        result = types.SimpleNamespace(
            returncode=1, stdout="", stderr="no metadata daemon\n"
        )
        stderr = io.StringIO()
        with (
            mock.patch.object(rdwebapps.subprocess, "run", return_value=result),
            contextlib.redirect_stderr(stderr),
        ):
            rdwebapps.trust_desktop_file(Path("/tmp/a.desktop"))
        self.assertIn("warning", stderr.getvalue())
        self.assertIn("no metadata daemon", stderr.getvalue())

    def test_missing_gio_warns_without_raising(self):
        stderr = io.StringIO()
        with (
            mock.patch.object(
                rdwebapps.subprocess, "run", side_effect=FileNotFoundError()
            ),
            contextlib.redirect_stderr(stderr),
        ):
            rdwebapps.trust_desktop_file(Path("/tmp/a.desktop"))
        self.assertIn("gio is not installed", stderr.getvalue())


class DesktopShortcutTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        root = Path(self.tempdir.name)
        self.manifest_path = root / "manifest.json"
        self.manifest_path.write_text(
            json.dumps(
                {
                    "resources": [
                        {
                            "id": "res-1",
                            "slug": "calculator",
                            "title": "Calculator",
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        self.apps = root / "applications"
        self.apps.mkdir()
        self.desktop = root / "Bureau"
        self.desktop.mkdir()
        self.launcher = self.apps / "rdwebapps-calculator.desktop"
        self.launcher.write_text(
            "[Desktop Entry]\nType=Application\nName=Calculator\n", encoding="utf-8"
        )
        self.patches = [
            mock.patch.object(rdwebapps, "MANIFEST_PATH", self.manifest_path),
            mock.patch.object(rdwebapps, "APPLICATIONS_DIR", self.apps),
            mock.patch.object(
                rdwebapps, "desktop_directory", return_value=self.desktop
            ),
            mock.patch.object(rdwebapps, "trust_desktop_file"),
        ]
        self.trust = None
        for patch in self.patches:
            result = patch.start()
            if patch.attribute == "trust_desktop_file":
                self.trust = result

    def tearDown(self):
        for patch in reversed(self.patches):
            patch.stop()
        self.tempdir.cleanup()

    def test_copies_launcher_as_executable_and_trusts_it(self):
        target = rdwebapps.create_desktop_shortcut("calculator")
        self.assertEqual(self.desktop / "rdwebapps-calculator.desktop", target)
        self.assertEqual(
            self.launcher.read_text(encoding="utf-8"),
            target.read_text(encoding="utf-8"),
        )
        self.assertEqual(0o755, target.stat().st_mode & 0o777)
        self.trust.assert_called_once_with(target)

    def test_replaces_an_existing_shortcut(self):
        target = self.desktop / "rdwebapps-calculator.desktop"
        target.write_text("old shortcut\n", encoding="utf-8")
        self.assertEqual(target, rdwebapps.create_desktop_shortcut("calculator"))
        self.assertIn("Name=Calculator", target.read_text(encoding="utf-8"))
        self.assertNotIn("old shortcut", target.read_text(encoding="utf-8"))

    def test_unknown_application_is_an_error(self):
        with self.assertRaises(rdwebapps.AppError):
            rdwebapps.create_desktop_shortcut("unknown")
        self.assertFalse(list(self.desktop.iterdir()))

    def test_missing_launcher_is_an_error(self):
        self.launcher.unlink()
        with self.assertRaises(rdwebapps.AppError) as caught:
            rdwebapps.create_desktop_shortcut("calculator")
        self.assertIn("run refresh", str(caught.exception))
        self.assertFalse(list(self.desktop.iterdir()))

    def test_missing_desktop_directory_is_an_error(self):
        self.desktop.rmdir()
        with self.assertRaises(rdwebapps.AppError) as caught:
            rdwebapps.create_desktop_shortcut("calculator")
        self.assertIn("desktop directory does not exist", str(caught.exception))
        self.trust.assert_not_called()


if __name__ == "__main__":
    unittest.main()
