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
import sys
import tempfile
import unittest
from pathlib import Path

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
            with self.assertRaises(SystemExit, msg=value):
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

    def test_parse_feed(self):
        resources, skipped = rdwebapps.parse_feed(FEED)
        self.assertEqual(["res-1", "res-2"], [r["id"] for r in resources])
        self.assertEqual(1, skipped)
        self.assertEqual("Comptabilit\u00e9", resources[0]["title"])
        self.assertEqual(ICON_BYTES, resources[0]["icon"])
        self.assertIsNone(resources[1]["icon"])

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
        with self.assertRaises(SystemExit) as raised:
            rdwebapps.parse_feed(b"<html><body>login</body></html>")
        self.assertIn("HTML page", str(raised.exception))

    def test_parse_feed_rejects_another_document(self):
        with self.assertRaises(SystemExit) as raised:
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
                "load_config",
                "lookup_password",
                "fetch_feed",
            )
        }
        rdwebapps.DATA_DIR = root / "data"
        rdwebapps.ICONS_DIR = rdwebapps.DATA_DIR / "icons"
        rdwebapps.APPLICATIONS_DIR = root / "applications"
        rdwebapps.MANIFEST_PATH = rdwebapps.DATA_DIR / "manifest.json"
        rdwebapps.load_config = lambda: {
            "feed_url": FEED_URL,
            "domain": "EXAMPLE",
            "username": "alice",
        }
        rdwebapps.lookup_password = lambda account, feed: "secret"
        self.feed = FEED
        rdwebapps.fetch_feed = lambda feed_url, account, password: self.response(self.feed)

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
        with self.assertRaises(SystemExit):
            self.refresh()
        self.assertEqual(before, rdwebapps.MANIFEST_PATH.read_text(encoding="utf-8"))

    def test_refresh_reports_the_response_when_it_is_not_xml(self):
        self.feed = b"Access denied"
        with self.assertRaises(SystemExit) as raised:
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


if __name__ == "__main__":
    unittest.main()
