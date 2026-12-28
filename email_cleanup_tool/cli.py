"""Command-line entry: GUI by default, optional unattended header pre-loader.

``python -m email_cleanup_tool`` opens the desktop window.
``python -m email_cleanup_tool --preload ...`` indexes headers into SQLite
and checkpoints the resume cursor on Ctrl+C.
"""

from __future__ import annotations

import argparse
import getpass
import os
import signal
import sys
from typing import Optional

from .backends.demo import DemoBackend
from .backends.gmail_imap import GmailImapOAuthBackend
from .backends.imap import ImapBackend
from .controller import SpamCleanerController
from .models import FolderId
from .paths import default_cache_path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="email-cleanup-tool",
        description="Inspect Spam or Inbox by sender on Gmail or any IMAP host and bulk-delete messages.",
    )
    parser.add_argument(
        "--preload",
        action="store_true",
        help="Run a resumable header pre-load without opening the GUI.",
    )
    parser.add_argument(
        "--backend",
        choices=("demo", "imap", "gmail"),
        default="demo",
        help="Backend used by --preload (default: demo). gmail uses IMAP + Google sign-in.",
    )
    parser.add_argument(
        "--folder",
        choices=("SPAM", "INBOX", "spam", "inbox"),
        default="INBOX",
        help="Folder to index (default: INBOX).",
    )
    parser.add_argument("--email", help="IMAP username or email address.")
    parser.add_argument("--username", help="IMAP username (alias for --email).")
    parser.add_argument("--host", default="imap.gmail.com", help="IMAP host (default: imap.gmail.com).")
    parser.add_argument("--port", type=int, default=993, help="IMAP port (default: 993).")
    parser.add_argument(
        "--security",
        choices=("ssl", "starttls"),
        default="ssl",
        help="IMAP security mode: ssl or starttls (default: ssl).",
    )
    parser.add_argument("--spam-folder", help="Optional Spam/Junk folder override.")
    parser.add_argument("--trash-folder", help="Optional Trash folder override.")
    parser.add_argument(
        "--credentials",
        help="Path to Desktop OAuth credentials.json for Gmail Google sign-in.",
    )
    parser.add_argument("--token", help="Optional path to token-imap.json.")
    parser.add_argument(
        "--cache",
        help=f"SQLite cache path (default: {default_cache_path()}).",
    )
    parser.add_argument(
        "--page-size",
        type=int,
        default=1000,
        help="Header page size (default: 1000).",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=None,
        help="Optional cap on pages fetched during --preload.",
    )
    return parser


def _folder(value: str) -> FolderId:
    return FolderId.INBOX if value.upper() == "INBOX" else FolderId.SPAM


def _make_backend(args: argparse.Namespace):
    if args.backend == "demo":
        return DemoBackend()
    if args.backend == "imap":
        username = args.username or args.email or os.environ.get("IMAP_USERNAME") or os.environ.get("GMAIL_ADDRESS") or ""
        password = os.environ.get("IMAP_PASSWORD") or os.environ.get("GMAIL_APP_PASSWORD") or ""
        if not password:
            password = getpass.getpass("IMAP password: ")
        return ImapBackend(
            username=username,
            password=password,
            host=args.host,
            port=args.port,
            security=args.security,
            spam_folder=args.spam_folder,
            trash_folder=args.trash_folder,
        )
    credentials = args.credentials or os.environ.get("GMAIL_CREDENTIALS") or "credentials.json"
    return GmailImapOAuthBackend(credentials_path=credentials, token_path=args.token)


def run_preload(args: argparse.Namespace) -> int:
    cache_path = args.cache or str(default_cache_path())
    controller = SpamCleanerController(cache_path=cache_path)
    controller.folder = _folder(args.folder)
    controller.page_size = max(1, int(args.page_size))
    stop = {"flag": False}

    def _handle_sigint(signum, frame) -> None:  # noqa: ARG001
        stop["flag"] = True
        print("\nStopping after the current page; cursor will be saved.", flush=True)

    signal.signal(signal.SIGINT, _handle_sigint)

    def progress(message: str, current: int, total: Optional[int]) -> None:
        suffix = f" / {total}" if total else ""
        print(f"\r{message} ({current}{suffix})   ", end="", flush=True)

    try:
        backend = _make_backend(args)
        print(f"Connecting ({backend.name})...", flush=True)
        controller.connect(backend)
        state = controller.sync_state()
        already = controller.indexed_count()
        print(
            f"Cache: {already} headers already indexed for {controller.folder.label}. "
            f"Resume complete={bool(state and state.complete)}",
            flush=True,
        )
        loaded = controller.preload_until_complete(
            progress=progress,
            cancelled=lambda: stop["flag"],
            max_pages=args.max_pages,
        )
        print()
        state = controller.sync_state()
        print(
            f"Indexed {controller.indexed_count()} headers "
            f"({loaded} new this run). Complete={bool(state and state.complete)}.",
            flush=True,
        )
        return 0
    except KeyboardInterrupt:
        print("\nInterrupted; progress saved to the local cache.", flush=True)
        return 130
    except Exception as exc:
        print(f"Pre-load failed: {exc}", file=sys.stderr)
        return 1
    finally:
        controller.close()


def run_gui() -> int:
    from .ui.app import launch_app

    launch_app()
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.preload:
        return run_preload(args)
    return run_gui()
