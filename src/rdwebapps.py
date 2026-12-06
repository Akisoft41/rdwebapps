#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Linux client for RemoteApps published through an RD Web feed.

Skeleton: subcommands are declared, implementation is pending.
See README.md, TODO.md and notes/rdweb-feed.md.

    rdwebapps login
    rdwebapps refresh
    rdwebapps launch <slug>
    rdwebapps list
    rdwebapps gui
"""
from __future__ import annotations

import argparse

APP_ID = "rdwebapps"
# The feed URL is read from ~/.config/rdwebapps/config.json, never hardcoded.


def not_implemented(name: str) -> None:
    raise SystemExit(f"{name}: not implemented yet (see TODO.md)")


def cmd_login(_args: argparse.Namespace) -> None:
    not_implemented("login")


def cmd_refresh(_args: argparse.Namespace) -> None:
    not_implemented("refresh")


def cmd_launch(_args: argparse.Namespace) -> None:
    not_implemented("launch")


def cmd_list(_args: argparse.Namespace) -> None:
    not_implemented("list")


def cmd_gui(_args: argparse.Namespace) -> None:
    not_implemented("gui")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=APP_ID,
        description="RemoteApps from an RD Web feed.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    login = sub.add_parser("login", help="store the account in the keyring")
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
