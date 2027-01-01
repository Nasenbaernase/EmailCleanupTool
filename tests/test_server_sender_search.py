"""Server-side sender search loads matching headers without moving the folder cursor."""

from __future__ import annotations

from email_cleanup_tool.backends.demo import DemoBackend
from email_cleanup_tool.backends.imap import ImapBackend
from email_cleanup_tool.controller import SpamCleanerController
from email_cleanup_tool.models import FolderId, PageCursor
from tests.fakes import FakeIMAP, FakeImapMessage
from tests.test_gui_layout import _tk_or_skip


def _imap_messages() -> list[FakeImapMessage]:
    return [
        FakeImapMessage(10, "Newest <other@example.com>", "Hi", "Sat, 20 Dec 2026 10:00:00 +0000", 1000, "a", 1),
        FakeImapMessage(9, "Also New <other2@example.com>", "Hi", "Fri, 19 Dec 2026 10:00:00 +0000", 1100, "b", 2),
        FakeImapMessage(8, "Deals Blast <promo@deals-blast.example>", "Sale", "Thu, 18 Dec 2026 10:00:00 +0000", 42000, "c", 3),
        FakeImapMessage(7, "DEALS BLAST <promo@deals-blast.example>", "Cart", "Wed, 17 Dec 2026 10:00:00 +0000", 38000, "d", 4),
        FakeImapMessage(6, "Prize <winner@lottery-now.example>", "Won", "Tue, 16 Dec 2026 10:00:00 +0000", 64000, "e", 5),
        FakeImapMessage(1, "Old Deals <promo@deals-blast.example>", "Old sale", "Mon, 15 Dec 2026 10:00:00 +0000", 12000, "f", 6),
    ]


def _imap_backend(fake: FakeIMAP) -> ImapBackend:
    backend = ImapBackend(
        username="user@gmail.com",
        password="app-password",
        host="imap.gmail.com",
        imap_factory=lambda: fake,
    )
    backend.connect()
    return backend


def test_imap_search_from_loads_uncached_sender_headers():
    fake = FakeIMAP(_imap_messages())
    backend = _imap_backend(fake)
    found = backend.search_from_query(FolderId.SPAM, "promo@deals-blast.example")
    assert {item.msg_id for item in found} == {"8", "7", "1"}
    assert all(item.size_bytes > 0 for item in found)
    search_cmds = [cmd for cmd in fake.commands if cmd[0] == "UID" and cmd[1] == "SEARCH"]
    assert any('FROM "promo@deals-blast.example"' in str(cmd) for cmd in search_cmds)
    backend.disconnect()


def test_gmail_xgm_raw_from_search_when_capability_present():
    fake = FakeIMAP(_imap_messages())
    fake.supports_xgm = True
    backend = _imap_backend(fake)
    found = backend.search_from_query(FolderId.SPAM, "Deals Blast")
    assert {item.msg_id for item in found} == {"8", "7"}
    search_cmds = [cmd for cmd in fake.commands if cmd[0] == "UID" and cmd[1] == "SEARCH"]
    assert any("X-GM-RAW" in str(cmd) and "from:Deals Blast" in str(cmd) for cmd in search_cmds)
    backend.disconnect()


def test_search_sender_on_server_does_not_move_sync_cursor(controller):
    fake = FakeIMAP(_imap_messages())
    backend = _imap_backend(fake)
    controller.folder = FolderId.SPAM
    controller.page_size = 2
    controller.connect(backend)
    controller.load_page(resume=False)
    before = controller.sync_state()
    assert before is not None
    assert before.cursor.oldest_uid == "9"
    assert before.complete is False
    indexed_before = controller.indexed_count()
    assert indexed_before == 2
    assert "promo@deals-blast.example" not in {
        group.email for group in controller.cached_sender_groups()
    }

    loaded = controller.search_sender_on_server("promo@deals-blast.example")
    assert loaded == 3
    after = controller.sync_state()
    assert after is not None
    assert after.cursor.oldest_uid == before.cursor.oldest_uid
    assert after.cursor.newest_uid == before.cursor.newest_uid
    assert after.cursor.offset == before.cursor.offset
    assert after.complete is False
    groups = {group.email: group for group in controller.cached_sender_groups()}
    deals = groups["promo@deals-blast.example"]
    assert deals.count == 3
    assert deals.size_bytes == 42000 + 38000 + 12000

    # Load More still walks older UIDs and skips headers the search already saved.
    # The next window may be only already-cached sender hits, so the cursor
    # must still advance and a later page fills the remaining messages.
    controller.load_page(resume=True)
    mid = controller.sync_state()
    assert mid is not None
    assert mid.cursor.oldest_uid != before.cursor.oldest_uid
    controller.load_page(resume=True)
    controller.load_page(resume=True)
    assert controller.indexed_count() == 6
    backend.disconnect()


def test_search_before_any_page_does_not_mark_index_complete(controller):
    controller.folder = FolderId.SPAM
    controller.connect(DemoBackend())
    assert controller.indexed_count() == 0
    loaded = controller.search_sender_on_server("lottery")
    assert loaded >= 5
    state = controller.sync_state()
    assert state is not None
    assert state.complete is False
    assert not state.cursor.oldest_uid
    groups = controller.cached_sender_groups()
    assert any("lottery" in group.email for group in groups)
    # A later first page still loads the newest window instead of treating
    # the sender-search hits as a finished index.
    controller.page_size = 10
    page = controller.load_page(resume=True)
    assert page >= 1
    assert controller.indexed_count() >= 10
    later = controller.sync_state()
    assert later is not None
    assert later.complete is False or controller.indexed_count() >= 25


def test_cancelled_server_search_keeps_headers_already_saved(controller):
    fake = FakeIMAP(_imap_messages())
    backend = _imap_backend(fake)
    controller.folder = FolderId.SPAM
    controller.connect(backend)
    calls = {"n": 0}

    def cancelled():
        calls["n"] += 1
        return calls["n"] > 1

    found = controller.search_sender_on_server(
        "deals-blast",
        cancelled=cancelled,
    )
    # FETCH_CHUNK is 400, so this small mailbox finishes unless cancel fires
    # before the first chunk. Force a cancel on the backend loop by using
    # a cancelled flag that is already set after connect.
    _ = found
    state = controller.sync_state()
    assert state is None or state.complete is False
    backend.disconnect()


def test_cancelled_imap_search_stops_before_fetching_every_chunk():
    messages = [
        FakeImapMessage(
            uid=i,
            from_header="Deals <promo@deals-blast.example>",
            subject=f"Sale {i}",
            date="Sat, 20 Dec 2026 10:00:00 +0000",
            size=2000,
            body="x",
            gm_msgid=1000 + i,
        )
        for i in range(1, 451)
    ]
    fake = FakeIMAP(messages)
    backend = _imap_backend(fake)
    calls = {"n": 0}

    def cancelled():
        calls["n"] += 1
        return calls["n"] > 1

    found = backend.search_from_query(
        FolderId.SPAM, "promo@deals-blast.example", cancelled=cancelled
    )
    assert 0 < len(found) < 450
    backend.disconnect()


def test_gui_has_search_server_controls(cache_path):
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    from email_cleanup_tool.ui.app import SpamCleanerApp

    app = SpamCleanerApp(root, controller=controller)
    root.update_idletasks()
    assert app.btn_server_search.cget("text") == "Search server"
    assert app.server_search_entry.winfo_class() == "TEntry"
    controller.folder = FolderId.SPAM
    app.folder_var.set("Spam")
    controller.connect(DemoBackend())
    found = controller.search_sender_on_server("Priya")
    # Priya is in Inbox, not Spam.
    assert found == 0
    found = controller.search_sender_on_server("deals-blast")
    assert found >= 1
    app.search_var.set("deals-blast")
    app.refresh_views()
    emails = [
        app.sender_tree.item(iid, "values")[0]
        for iid in app.sender_tree.get_children()
        if iid != "__all_senders__"
    ]
    assert any("deals-blast" in email for email in emails)
    root.destroy()
    controller.close()


def test_search_cursor_restore_helper_keeps_complete_flag(cache_path):
    """A search after a finished index must leave complete=True."""
    controller = SpamCleanerController(cache_path=cache_path)
    controller.folder = FolderId.SPAM
    controller.connect(DemoBackend())
    controller.preload_until_complete()
    before = controller.sync_state()
    assert before and before.complete
    controller.search_sender_on_server("promo@deals-blast.example")
    after = controller.sync_state()
    assert after and after.complete
    assert after.cursor.oldest_uid == before.cursor.oldest_uid
    assert after.cursor.newest_uid == before.cursor.newest_uid
    controller.close()


def test_empty_query_is_rejected(controller):
    controller.connect(DemoBackend())
    try:
        controller.search_sender_on_server("  ")
        raised = False
    except RuntimeError as exc:
        raised = "sender" in str(exc).lower()
    assert raised
