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


def _uid_search_criteria(fake: FakeIMAP) -> list[str]:
    found = []
    for cmd in fake.commands:
        if cmd[0] == "UID" and cmd[1] == "SEARCH":
            args = cmd[2]
            found.append(" ".join(str(a) for a in args if a is not None))
    return found


def test_later_pages_search_bounded_uid_windows():
    fake = FakeIMAP(_many(6))
    backend = ImapBackend(
        username="user@gmail.com",
        password="app-password",
        imap_factory=lambda: fake,
    )
    backend.connect()
    first = backend.fetch_page(FolderId.SPAM, page_size=2)
    second = backend.fetch_page(FolderId.SPAM, page_size=2, cursor=first.cursor)
    assert [m.msg_id for m in second.messages] == ["4", "3"]
    criteria = _uid_search_criteria(fake)
    assert criteria
    assert all("ALL" not in item for item in criteria)
    assert any(item.startswith("UID ") and ":" in item for item in criteria)
    # Remaining UIDs after the first page are 1..4. The search must stay inside
    # that older window and must not ask for the whole folder.
    assert all(item != "ALL" for item in criteria)
    backend.delete_ids(FolderId.SPAM, ["6"], DeleteMode.TRASH)
    fake.drop_after_commands = fake._command_count + 1
    resumed = backend.fetch_page(FolderId.SPAM, page_size=2, cursor=first.cursor)
    assert resumed.messages
    backend.disconnect()


def test_first_page_fetches_headers_in_chunks():
    fake = FakeIMAP(_many(1000))
    backend = ImapBackend(
        username="user@gmail.com",
        password="app-password",
        imap_factory=lambda: fake,
    )
    backend.connect()
    saved: list[int] = []

    def on_messages(messages):
        saved.append(len(messages))

    page = backend.fetch_page(FolderId.SPAM, page_size=1000, on_messages=on_messages)
    fetches = [cmd for cmd in fake.commands if cmd[0] == "FETCH"]
    assert len(page.messages) == 1000
    assert len(fetches) >= 3
    assert saved
    assert max(saved) <= IMAP_FETCH_CHUNK
    backend.disconnect()


def test_sparse_uids_still_page_without_search_all():
    messages = [
        FakeImapMessage(uid, f"S <s{uid}@example.com>", f"M{uid}", "Sat, 20 Dec 2026 10:00:00 +0000", 100, "b", uid)
        for uid in (10, 40, 90, 200, 450, 900)
    ]
    fake = FakeIMAP(messages)
    backend = ImapBackend(
        username="user@example.com",
        password="secret",
        host="imap.example.com",
        imap_factory=lambda: fake,
    )
    backend.connect()
    first = backend.fetch_page(FolderId.SPAM, page_size=2)
    assert [m.msg_id for m in first.messages] == ["900", "450"]
    second = backend.fetch_page(FolderId.SPAM, page_size=2, cursor=first.cursor)
    assert [m.msg_id for m in second.messages] == ["200", "90"]
    third = backend.fetch_page(FolderId.SPAM, page_size=2, cursor=second.cursor)
    assert [m.msg_id for m in third.messages] == ["40", "10"]
    assert third.cursor.complete is True
    assert all("ALL" not in item for item in _uid_search_criteria(fake))
    backend.disconnect()


def test_refresh_new_mail_empty_result_does_not_reload_newest_page():
    fake = FakeIMAP(_many(4))
    backend = ImapBackend(
        username="user@gmail.com",
        password="app-password",
        imap_factory=lambda: fake,
    )
    backend.connect()
    first = backend.fetch_page(FolderId.SPAM, page_size=4)
    assert first.cursor.newest_uid == "4"
    refreshed = backend.fetch_page(
        FolderId.SPAM,
        page_size=4,
        cursor=first.cursor,
        newer_than_uid=first.cursor.newest_uid,
    )
    assert refreshed.messages == []
    assert refreshed.cursor.complete is True
    backend.disconnect()


def test_highest_uid_falls_back_when_sequence_fetch_fails():
    fake = FakeIMAP(_many(5))
    original_fetch = fake.fetch

    def flaky_fetch(message_set, spec):
        if spec == "(UID)":
            raise OSError("socket error: connection reset")
        return original_fetch(message_set, spec)

    fake.fetch = flaky_fetch  # type: ignore[method-assign]
    backend = ImapBackend(
        username="user@example.com",
        password="secret",
        host="imap.example.com",
        imap_factory=lambda: fake,
    )
    backend.connect()
    first = backend.fetch_page(FolderId.SPAM, page_size=3)
    fake.messages.append(
        FakeImapMessage(6, "New <new@example.com>", "New", "Sat, 20 Dec 2026 10:00:00 +0000", 100, "b", 2006)
    )
    fake._rebuild_index()
    refreshed = backend.fetch_page(
        FolderId.SPAM,
        page_size=3,
        cursor=first.cursor,
        newer_than_uid=first.cursor.newest_uid,
    )
    assert [m.msg_id for m in refreshed.messages] == ["6"]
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
