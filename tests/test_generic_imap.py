"""Generic IMAP host, folder discovery, delete paths, dialog, and CLI flags."""

from __future__ import annotations

import tkinter as tk

from email_cleanup_tool.backends.imap import ImapBackend, ImapGmailBackend, discover_special_folders
from email_cleanup_tool.cli import build_parser
from email_cleanup_tool.models import DeleteMode, FolderId
from email_cleanup_tool.ui.dialogs import ConnectionDialog, IMAP_MODE
from tests.fakes import FakeIMAP, FakeImapMessage
from tests.test_gui_layout import _tk_or_skip


def _msg(uid=1, folder="SPAM"):
    return FakeImapMessage(
        uid,
        "Spam Bot <spam@example.com>",
        "Hello",
        "Sat, 20 Dec 2026 10:00:00 +0000",
        4096,
        "body",
        9000 + uid,
        folder=folder,
    )


def test_imap_backend_custom_host_port_ssl_and_starttls():
    fake_ssl = FakeIMAP([_msg()])
    ssl_backend = ImapBackend(
        username="user@example.com",
        password="secret-pass",
        host="imap.example.com",
        port=993,
        security="ssl",
        imap_factory=lambda: fake_ssl,
    )
    ssl_backend.connect()
    assert ssl_backend.host == "imap.example.com"
    assert ssl_backend.port == 993
    assert ssl_backend.security == "ssl"
    assert fake_ssl.starttls_called is False
    ssl_backend.disconnect()

    fake_tls = FakeIMAP([_msg()])
    tls_backend = ImapBackend(
        username="mailbox-user",
        password="secret-pass",
        host="mail.example.com",
        port=143,
        security="starttls",
        imap_factory=lambda: fake_tls,
    )
    tls_backend.connect()
    assert tls_backend.security == "starttls"
    assert fake_tls.starttls_called is True
    tls_backend.disconnect()


def test_special_use_and_provider_folder_fallbacks():
    outlook = discover_special_folders(
        [
            b'(\\HasNoChildren) "/" "INBOX"',
            b'(\\HasNoChildren \\Junk) "/" "Junk E-mail"',
            b'(\\HasNoChildren \\Trash) "/" "Deleted Items"',
        ]
    )
    assert outlook["spam"] == "Junk E-mail"
    assert outlook["trash"] == "Deleted Items"

    yahoo = discover_special_folders(
        [
            b'(\\HasNoChildren) "/" "INBOX"',
            b'(\\HasNoChildren) "/" "Bulk Mail"',
            b'(\\HasNoChildren) "/" "Trash"',
        ]
    )
    assert yahoo["spam"] == "Bulk Mail"
    assert yahoo["trash"] == "Trash"

    dovecot = discover_special_folders(
        [
            b'(\\HasNoChildren) "/" "INBOX"',
            b'(\\HasNoChildren) "/" "INBOX.Junk"',
            b'(\\HasNoChildren) "/" "INBOX.Trash"',
        ]
    )
    assert dovecot["spam"] == "INBOX.Junk"
    assert dovecot["trash"] == "INBOX.Trash"

    override = discover_special_folders(
        [b'(\\HasNoChildren) "/" "INBOX"'],
        spam_override="My Spam",
        trash_override="My Trash",
    )
    assert override["spam"] == "My Spam"
    assert override["trash"] == "My Trash"


def test_move_uses_uid_move_when_advertised_otherwise_copy_expunge():
    fake_move = FakeIMAP([_msg(8)], supports_move=True)
    backend = ImapBackend(
        username="user@gmail.com",
        password="app-password",
        imap_factory=lambda: fake_move,
    )
    backend.connect()
    backend.delete_ids(FolderId.SPAM, ["8"], DeleteMode.TRASH)
    move_cmds = [cmd for cmd in fake_move.commands if cmd[0] == "UID" and cmd[1] == "MOVE"]
    copy_cmds = [cmd for cmd in fake_move.commands if cmd[0] == "UID" and cmd[1] == "COPY"]
    assert move_cmds
    assert not copy_cmds
    backend.disconnect()

    fake_copy = FakeIMAP([_msg(8)], supports_move=False)
    backend2 = ImapBackend(
        username="user@example.com",
        password="secret-pass",
        host="imap.example.com",
        imap_factory=lambda: fake_copy,
    )
    backend2.connect()
    backend2.delete_ids(FolderId.SPAM, ["8"], DeleteMode.TRASH)
    assert any(cmd[0] == "UID" and cmd[1] == "COPY" for cmd in fake_copy.commands)
    assert any(cmd[0] == "UID" and cmd[1] == "STORE" for cmd in fake_copy.commands)
    assert any(cmd[0] == "UID" and cmd[1] == "EXPUNGE" for cmd in fake_copy.commands)
    assert not any(cmd[0] == "EXPUNGE" for cmd in fake_copy.commands)
    backend2.disconnect()


def test_standard_vs_gmail_permanent_delete():
    gmail_fake = FakeIMAP([_msg(10), _msg(9)])
    gmail = ImapGmailBackend("user@gmail.com", "app-password", imap_factory=lambda: gmail_fake)
    gmail.connect()
    gmail.delete_ids(FolderId.SPAM, ["10"], DeleteMode.PERMANENT)
    # Gmail path selects Trash after moving the message there.
    selected = [cmd[1] for cmd in gmail_fake.commands if cmd[0] == "SELECT"]
    assert any("Trash" in name for name in selected)
    gmail.disconnect()

    standard_fake = FakeIMAP(
        [_msg(4)],
        list_lines=[
            b'(\\HasNoChildren) "/" "INBOX"',
            b'(\\HasNoChildren \\Junk) "/" "Junk"',
            b'(\\HasNoChildren \\Trash) "/" "Trash"',
        ],
        supports_move=False,
    )
    standard_fake.selected = "Junk"
    standard = ImapBackend(
        username="user@example.com",
        password="secret-pass",
        host="imap.example.com",
        imap_factory=lambda: standard_fake,
    )
    standard.connect()
    standard.delete_ids(FolderId.SPAM, ["4"], DeleteMode.PERMANENT)
    # Standard IMAP expunges in the current folder and does not require Trash.
    assert any(cmd[0] == "UID" and cmd[1] == "STORE" for cmd in standard_fake.commands)
    leftover = [m for m in standard_fake.messages if not getattr(m, "deleted", False)]
    assert leftover == []
    standard.disconnect()


def test_account_key_isolates_hosts_and_usernames():
    a = ImapBackend(username="User@Example.com", password="x", host="imap.gmail.com")
    b = ImapBackend(username="User@Example.com", password="x", host="imap.example.com")
    c = ImapBackend(username="other@example.com", password="x", host="imap.example.com")
    assert a.account_key() == "imap:imap.gmail.com:user@example.com"
    assert b.account_key() == "imap:imap.example.com:user@example.com"
    assert a.account_key() != b.account_key()
    assert b.account_key() != c.account_key()


def test_connection_dialog_imap_preset_fields():
    root = _tk_or_skip()
    root.deiconify()
    dialog = ConnectionDialog(root)
    assert dialog.folder.get() == "Inbox"
    dialog.mode.set(IMAP_MODE)
    dialog._sync_fields()
    root.update_idletasks()
    assert dialog.preset.get() == "Gmail"
    assert dialog.preset_combo.winfo_class() == "TCombobox"
    dialog.preset.set("Yahoo Mail")
    dialog._apply_preset()
    assert dialog.host.get() == "imap.mail.yahoo.com"
    assert dialog.port.get() == "993"
    assert dialog.security.get() == "SSL/TLS"
    dialog.host.set("imap.custom.test")
    dialog.port.set("143")
    dialog.security.set("STARTTLS")
    assert dialog.host_entry.winfo_class() == "TEntry"
    assert dialog.imap_pass_entry.cget("show")
    dialog.destroy()
    root.destroy()


def test_cli_imap_host_port_security_flags():
    parser = build_parser()
    args = parser.parse_args(
        [
            "--preload",
            "--backend",
            "imap",
            "--host",
            "imap.fastmail.com",
            "--port",
            "143",
            "--security",
            "starttls",
            "--email",
            "user@fastmail.com",
        ]
    )
    assert args.host == "imap.fastmail.com"
    assert args.port == 143
    assert args.security == "starttls"
