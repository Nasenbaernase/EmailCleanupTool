"""Header-count box, default page size, Refresh loading, and Gmail paging."""

from __future__ import annotations

import time
import tkinter as tk

import pytest

from email_cleanup_tool.backends.demo import DemoBackend
from email_cleanup_tool.backends.gmail_api import GmailApiBackend
from email_cleanup_tool.backends.imap_gmail import ImapGmailBackend
from email_cleanup_tool.controller import SpamCleanerController
from email_cleanup_tool.models import DEFAULT_PAGE_SIZE, FolderId
from email_cleanup_tool.ui import app as app_module
from email_cleanup_tool.ui.app import SpamCleanerApp
from tests.fakes import FakeGmailService, FakeIMAP, FakeImapMessage, gmail_message
from tests.test_gui_layout import _tk_or_skip


def _wait_until_idle(root: tk.Tk, app: SpamCleanerApp, timeout: float = 5.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        root.update()
        if not app._busy:
            return
        time.sleep(0.02)
    raise AssertionError("Background work did not finish")


def test_default_page_size_is_1000():
    assert DEFAULT_PAGE_SIZE == 1000


def test_controller_uses_default_page_size(cache_path):
    controller = SpamCleanerController(cache_path=cache_path)
    assert controller.page_size == 1000
    controller.close()


def test_ok_updates_page_size_without_fetching(cache_path, monkeypatch):
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    app = SpamCleanerApp(root, controller=controller)
    root.update_idletasks()

    fetches: list[int] = []
    backend = DemoBackend()
    controller.connect(backend)
    original = backend.fetch_page

    def spy(*args, **kwargs):
        fetches.append(kwargs.get("page_size") or (args[1] if len(args) > 1 else None))
        return original(*args, **kwargs)

    backend.fetch_page = spy  # type: ignore[method-assign]

    app.page_size_var.set("1000")
    assert app.apply_header_limit() is True
    assert controller.page_size == 1000
    assert app.status_var.get() == "Header limit set to 1000. Click Refresh to load."
    assert fetches == []
    assert controller.indexed_count() == 0

    app.page_size_var.set("2500")
    assert app.apply_header_limit() is True
    assert controller.page_size == 2500
    assert fetches == []

    root.destroy()
    controller.close()


def test_ok_rejects_invalid_header_counts(cache_path, monkeypatch):
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    app = SpamCleanerApp(root, controller=controller)
    errors: list[str] = []
    monkeypatch.setattr(
        app_module.messagebox,
        "showerror",
        lambda title, message, **kwargs: errors.append(message),
    )

    for bad in ("", "0", "-5", "12.5", "abc", "1e3"):
        app.page_size_var.set(bad)
        assert app.apply_header_limit() is False
        assert controller.page_size == DEFAULT_PAGE_SIZE
    assert errors
    assert all("positive whole number" in message for message in errors)

    root.destroy()
    controller.close()


def test_refresh_loads_headers_with_configured_count(cache_path):
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    app = SpamCleanerApp(root, controller=controller)
    backend = DemoBackend()
    controller.folder = FolderId.SPAM
    controller.connect(backend)

    seen: list[int] = []
    original = backend.fetch_page

    def spy(folder, page_size, *args, **kwargs):
        seen.append(page_size)
        return original(folder, page_size, *args, **kwargs)

    backend.fetch_page = spy  # type: ignore[method-assign]

    app.page_size_var.set("1000")
    assert app.apply_header_limit() is True
    assert seen == []

    app.refresh_new_mail()
    _wait_until_idle(root, app)
    assert seen == [1000]
    assert controller.indexed_count() >= 25

    root.destroy()
    controller.close()


def test_gmail_api_fetch_page_1000_uses_multiple_list_calls():
    messages = [
        gmail_message(
            f"id{i}",
            "spam@example.com",
            f"Subject {i}",
            "Sat, 20 Dec 2026 10:00:00 +0000",
            2048,
        )
        for i in range(1000)
    ]
    service = FakeGmailService(messages)
    backend = GmailApiBackend(service=service)
    backend.connect()
    page = backend.fetch_page(FolderId.SPAM, page_size=1000)
    assert len(page.messages) == 1000
    assert len(service.list_calls) >= 2
    assert all(call["maxResults"] <= 500 for call in service.list_calls)
    assert service.list_calls[0]["maxResults"] == 500
    backend.disconnect()


def test_demo_and_imap_honor_page_size_1000():
    demo = DemoBackend()
    demo.connect()
    demo_page = demo.fetch_page(FolderId.SPAM, page_size=1000)
    # Demo has fewer than 1000 messages; it still accepts the requested count.
    assert 25 <= len(demo_page.messages) <= 40
    demo.disconnect()

    imap_messages = [
        FakeImapMessage(
            uid=i,
            from_header=f"Sender <s{i}@example.com>",
            subject=f"Msg {i}",
            date="Sat, 20 Dec 2026 10:00:00 +0000",
            size=4096,
            body="body",
            gm_msgid=10_000 + i,
        )
        for i in range(1, 1001)
    ]
    fake = FakeIMAP(imap_messages)
    imap = ImapGmailBackend("user@gmail.com", "abcd efgh ijkl mnop", imap_factory=lambda: fake)
    imap.connect()
    imap_page = imap.fetch_page(FolderId.SPAM, page_size=1000)
    assert len(imap_page.messages) == 1000
    imap.disconnect()
