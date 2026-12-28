"""IMAP loading: skip cached UIDs, cancel cursor, reconnect, chunk size."""

from email_cleanup_tool.backends.imap import ImapBackend
from email_cleanup_tool.models import DeleteMode, FolderId, PageCursor
from email_cleanup_tool.queries import IMAP_FETCH_CHUNK
from tests.fakes import FakeIMAP, FakeImapMessage


def _many(count: int) -> list[FakeImapMessage]:
    return [
        FakeImapMessage(
            uid=i,
            from_header=f"Sender <s{i}@example.com>",
            subject=f"Msg {i}",
            date="Sat, 20 Dec 2026 10:00:00 +0000",
            size=2048,
            body="body",
            gm_msgid=1000 + i,
        )
        for i in range(count, 0, -1)
    ]


def test_fetch_chunk_size_is_400():
    assert IMAP_FETCH_CHUNK == 400


def test_skip_ids_does_not_refetch_cached_headers():
    fake = FakeIMAP(_many(5))
    backend = ImapBackend(
        username="user@gmail.com",
        password="app-password",
        imap_factory=lambda: fake,
    )
    backend.connect()
    page = backend.fetch_page(FolderId.SPAM, page_size=5, skip_ids={"5", "4"})
    assert {m.msg_id for m in page.messages} == {"3", "2", "1"}
    backend.disconnect()


def test_cancel_does_not_advance_past_unfetched_uids():
    fake = FakeIMAP(_many(450))
    backend = ImapBackend(
        username="user@example.com",
        password="secret",
        host="imap.example.com",
        imap_factory=lambda: fake,
    )
    backend.connect()
    calls = {"n": 0}

    def cancelled():
        calls["n"] += 1
        return calls["n"] > 1

    page = backend.fetch_page(FolderId.SPAM, page_size=450, cancelled=cancelled)
    assert page.cursor.complete is False
    if page.messages:
        oldest_fetched = min(int(m.msg_id) for m in page.messages)
        assert page.cursor.oldest_uid == str(oldest_fetched)
        resume = backend.fetch_page(
            FolderId.SPAM,
            page_size=450,
            cursor=page.cursor,
            skip_ids={m.msg_id for m in page.messages},
        )
        resumed_ids = {m.msg_id for m in resume.messages}
        assert resumed_ids.isdisjoint({m.msg_id for m in page.messages})
        assert resumed_ids
    backend.disconnect()


def test_imap_reconnects_after_socket_drop():
    fake = FakeIMAP(_many(3))
    backend = ImapBackend(
        username="user@example.com",
        password="secret",
        host="imap.example.com",
        imap_factory=lambda: fake,
    )
    backend.connect()
    fake.drop_after_commands = fake._command_count + 1
    page = backend.fetch_page(FolderId.SPAM, page_size=3)
    assert len(page.messages) == 3
    backend.disconnect()


def test_uid_cache_is_cleared_after_delete_and_reconnect():
    fake = FakeIMAP(_many(6))
    backend = ImapBackend(
        username="user@gmail.com",
        password="app-password",
        imap_factory=lambda: fake,
    )
    backend.connect()
    first = backend.fetch_page(FolderId.SPAM, page_size=2)
    backend.fetch_page(FolderId.SPAM, page_size=2, cursor=first.cursor)
    assert backend._uid_cache
    backend.delete_ids(FolderId.SPAM, ["6"], DeleteMode.TRASH)
    assert backend._uid_cache == {}
    backend.fetch_page(FolderId.SPAM, page_size=2, cursor=first.cursor)
    assert backend._uid_cache
    fake.drop_after_commands = fake._command_count + 1
    backend.fetch_page(FolderId.SPAM, page_size=1, cursor=first.cursor)
    searches_before = len(
        [cmd for cmd in fake.commands if cmd[0] == "UID" and cmd[1] == "SEARCH"]
    )
    backend.fetch_page(FolderId.SPAM, page_size=1, cursor=first.cursor)
    searches_after = len(
        [cmd for cmd in fake.commands if cmd[0] == "UID" and cmd[1] == "SEARCH"]
    )
    # Reconnect cleared the cache, so the next Load More searches again.
    assert searches_after == searches_before + 1
    assert backend._uid_cache
    backend.disconnect()


def test_delete_reconnect_reselects_source_folder():
    fake = FakeIMAP(_many(3))
    backend = ImapBackend(
        username="user@gmail.com",
        password="app-password",
        imap_factory=lambda: fake,
    )
    backend.connect()
    fake.drop_after_commands = fake._command_count + 1
    result = backend.delete_ids(FolderId.SPAM, ["3"], DeleteMode.TRASH)
    assert result.deleted == 1
    selected = [cmd[1] for cmd in fake.commands if cmd[0] == "SELECT"]
    assert selected
    assert "Spam" in selected[-1] or selected[-1] == "[Gmail]/Spam"
    leftover = backend.fetch_page(FolderId.SPAM, page_size=10)
    assert "3" not in {m.msg_id for m in leftover.messages}
    backend.disconnect()


def test_load_more_search_does_not_need_full_all_after_first_page():
    fake = FakeIMAP(_many(6))
    backend = ImapBackend(
        username="user@gmail.com",
        password="app-password",
        imap_factory=lambda: fake,
    )
    backend.connect()
    first = backend.fetch_page(FolderId.SPAM, page_size=2)
    assert first.cursor.oldest_uid == "5"
    second = backend.fetch_page(FolderId.SPAM, page_size=2, cursor=first.cursor)
    assert [m.msg_id for m in second.messages] == ["4", "3"]
    backend.disconnect()
    _ = PageCursor
