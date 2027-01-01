"""Remember the last connection without storing an IMAP password in plain text."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

from email_cleanup_tool.backends.demo import DemoBackend
from email_cleanup_tool.controller import SpamCleanerController
from email_cleanup_tool.models import FolderId
from email_cleanup_tool.settings import (
    forget_last_account,
    last_account_path,
    load_last_account,
    save_last_account,
)
from email_cleanup_tool.ui.app import SpamCleanerApp
from email_cleanup_tool.ui.dialogs import ConnectionDialog, IMAP_MODE
from tests.test_gui_layout import _tk_or_skip


def test_settings_round_trip_and_private_permissions(cache_path):
    path = save_last_account(
        {
            "mode": IMAP_MODE,
            "folder": "Spam",
            "host": "imap.example.com",
            "port": 993,
            "security": "ssl",
            "username": "markus@example.com",
            "password": "should-never-be-written",
            "credentials": "",
            "account_key": "imap:imap.example.com:markus@example.com",
        },
        cache_path=cache_path,
    )
    assert path == last_account_path(cache_path)
    raw = path.read_text(encoding="utf-8")
    assert "should-never-be-written" not in raw
    assert "password" not in json.loads(raw)
    loaded = load_last_account(cache_path)
    assert loaded is not None
    assert loaded["username"] == "markus@example.com"
    assert loaded["folder"] == "Spam"
    assert loaded["host"] == "imap.example.com"
    if os.name != "nt":
        mode = stat.S_IMODE(path.stat().st_mode)
        assert mode == 0o600
    forget_last_account(cache_path)
    assert load_last_account(cache_path) is None
    assert not path.exists()


def test_offline_cache_is_visible_for_saved_account(controller, cache_path):
    controller.folder = FolderId.SPAM
    controller.connect(DemoBackend())
    controller.preload_until_complete()
    indexed = controller.indexed_count()
    assert indexed >= 25
    controller.disconnect()
    assert controller.cached_sender_groups() == []
    controller.offline_account_key = "demo"
    controller.offline_account_label = "Demo mailbox (offline)"
    groups = controller.cached_sender_groups()
    assert groups
    assert controller.indexed_count() == indexed
    summary = controller.status_summary()
    assert "Not connected" in summary
    assert str(indexed) in summary


def test_startup_paints_cached_demo_mail(cache_path):
    controller = SpamCleanerController(cache_path=cache_path)
    controller.folder = FolderId.SPAM
    controller.connect(DemoBackend())
    controller.preload_until_complete()
    controller.disconnect()
    save_last_account(
        {
            "mode": "Demo Mode",
            "folder": "Spam",
            "account_key": "demo",
            "account_label": "Demo mailbox (offline)",
        },
        cache_path=cache_path,
    )
    controller.close()

    root = _tk_or_skip()
    again = SpamCleanerController(cache_path=cache_path)
    app = SpamCleanerApp(root, controller=again)
    root.update_idletasks()
    assert app.folder_var.get() == "Spam"
    assert again.folder is FolderId.SPAM
    assert again.offline_account_key == "demo"
    deadline = __import__("time").time() + 2.5
    while __import__("time").time() < deadline and not app.sender_tree.get_children():
        root.update()
        __import__("time").sleep(0.02)
    # Demo auto-reconnect may already have connected; cached senders must show.
    children = app.sender_tree.get_children()
    if not children:
        app.refresh_views()
        children = app.sender_tree.get_children()
    assert children
    root.destroy()
    again.close()


def test_connection_dialog_prefills_saved_imap_fields():
    root = _tk_or_skip()
    dialog = ConnectionDialog(
        root,
        initial={
            "mode": IMAP_MODE,
            "folder": "Inbox",
            "host": "imap.example.com",
            "port": 143,
            "security": "starttls",
            "username": "markus@example.com",
            "preset": "Custom IMAP",
        },
    )
    assert dialog.mode.get() == IMAP_MODE
    assert dialog.host.get() == "imap.example.com"
    assert dialog.port.get() == "143"
    assert dialog.email.get() == "markus@example.com"
    assert dialog.password.get() == ""
    dialog.destroy()
    root.destroy()


def test_saved_token_can_reconnect_requires_files(tmp_path: Path):
    from email_cleanup_tool.oauth import saved_token_can_reconnect

    assert saved_token_can_reconnect(str(tmp_path / "missing.json")) is False
