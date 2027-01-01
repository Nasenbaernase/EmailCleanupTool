"""Delete ALL must total RFC822.SIZE for cached and uncached candidates."""

from __future__ import annotations

from email_cleanup_tool.backends.demo import DemoBackend
from email_cleanup_tool.backends.imap import ImapBackend
from email_cleanup_tool.controller import SpamCleanerController
from email_cleanup_tool.models import DeleteMode, DeleteScope, FolderId
from tests.fakes import FakeIMAP, FakeImapMessage


def _imap_messages() -> list[FakeImapMessage]:
    return [
        FakeImapMessage(10, "Deals <promo@deals-blast.example>", "Sale", "Sat, 20 Dec 2026 10:00:00 +0000", 42000, "a", 1),
        FakeImapMessage(9, "Other <other@example.com>", "Hi", "Fri, 19 Dec 2026 10:00:00 +0000", 1100, "b", 2),
        FakeImapMessage(8, "Deals <promo@deals-blast.example>", "Cart", "Thu, 18 Dec 2026 10:00:00 +0000", 38000, "c", 3),
        FakeImapMessage(7, "Deals <promo@deals-blast.example>", "Old", "Wed, 17 Dec 2026 10:00:00 +0000", 12000, "d", 4),
        FakeImapMessage(6, "Prize <winner@lottery-now.example>", "Won", "Tue, 16 Dec 2026 10:00:00 +0000", 64000, "e", 5),
    ]


def test_delete_all_size_includes_uncached_imap_messages(controller):
    fake = FakeIMAP(_imap_messages())
    backend = ImapBackend(
        username="user@gmail.com",
        password="app-password",
        host="imap.gmail.com",
        imap_factory=lambda: fake,
    )
    backend.connect()
    controller.folder = FolderId.SPAM
    controller.page_size = 2
    controller.connect(backend)
    controller.load_page(resume=False)
    sender = "promo@deals-blast.example"
    cached_ids = controller.loaded_ids_for_senders([sender])
    cached_bytes = controller.cache.total_size_bytes(
        controller.account_key, "SPAM", msg_ids=cached_ids
    )
    # Newest page is UIDs 10 and 9, so only one deals message is cached.
    assert cached_ids == ["10"]
    assert cached_bytes == 42000

    resolved = controller.resolve_delete_ids([sender], DeleteScope.ALL_IN_FOLDER)
    assert set(resolved.ids) == {"10", "8", "7"}
    known_bytes, unknown = controller.ensure_headers_cached(resolved.ids)
    assert unknown == 0
    assert known_bytes == 42000 + 38000 + 12000
    # Headers for the previously uncached matches are now in the cache.
    groups = {group.email: group for group in controller.cached_sender_groups()}
    assert groups[sender].count == 3
    assert groups[sender].size_bytes == 92000
    state = controller.sync_state()
    assert state is not None
    assert state.cursor.oldest_uid == "9"
    assert state.complete is False

    result = controller.delete_messages(resolved, DeleteMode.TRASH)
    assert result.deleted == 3
    assert result.freed_bytes == 92000
    backend.disconnect()


def test_demo_delete_all_size_is_not_limited_to_cached_page(controller):
    controller.folder = FolderId.SPAM
    controller.page_size = 8
    controller.connect(DemoBackend())
    controller.load_page(resume=False)
    sender = "promo@deals-blast.example"
    cached_ids = controller.loaded_ids_for_senders([sender])
    cached_bytes = controller.size_for_ids(cached_ids)
    resolved = controller.resolve_delete_ids([sender], DeleteScope.ALL_IN_FOLDER)
    known_bytes, unknown = controller.ensure_headers_cached(resolved.ids)
    assert unknown == 0
    assert len(resolved.ids) >= len(cached_ids)
    if len(resolved.ids) > len(cached_ids):
        assert known_bytes > cached_bytes
    result = controller.delete_messages(resolved, DeleteMode.TRASH)
    assert result.deleted == len(resolved.ids)
    assert result.freed_bytes == known_bytes


def test_unknown_size_is_reported_when_headers_cannot_be_fetched(controller):
    controller.folder = FolderId.SPAM
    controller.connect(DemoBackend())
    controller.page_size = 5
    controller.load_page(resume=False)
    known, unknown = controller.ensure_headers_cached(["missing-id"])
    assert known == 0
    assert unknown == 1
