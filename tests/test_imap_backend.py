"""ImapGmailBackend with a mocked IMAP4_SSL client."""

import pytest

from email_cleanup_tool.backends.base import BackendError
from email_cleanup_tool.backends.imap_gmail import ImapGmailBackend
from email_cleanup_tool.models import DeleteMode, FolderId
from tests.fakes import FakeIMAP, FakeImapMessage


def _messages():
    return [
        FakeImapMessage(10, "Deals Blast <Promo@Deals-Blast.example>", "Sale", "Sat, 20 Dec 2026 10:00:00 +0000", 42000, "Buy now", 1001),
        FakeImapMessage(9, "DEALS BLAST <promo@deals-blast.example>", "Cart", "Fri, 19 Dec 2026 10:00:00 +0000", 38000, "Cart waiting", 1002),
        FakeImapMessage(8, "Prize <winner@lottery-now.example>", "You won", "Thu, 18 Dec 2026 10:00:00 +0000", 64000, "Claim prize", 1003),
        FakeImapMessage(3, "Inbox Friend <friend@example.com>", "Hello", "Wed, 17 Dec 2026 10:00:00 +0000", 5000, "Hi", 1004, folder="INBOX"),
    ]


def _backend(fake: FakeIMAP) -> ImapGmailBackend:
    backend = ImapGmailBackend("user@gmail.com", "abcd efgh ijkl mnop", imap_factory=lambda: fake)
    backend.connect()
    return backend


def test_imap_fetches_headers_rfc822_size_and_groups_mixed_case():
    fake = FakeIMAP(_messages())
    backend = _backend(fake)
    page = backend.fetch_page(FolderId.SPAM, page_size=10)
    assert len(page.messages) == 3
    assert {m.sender_email for m in page.messages} == {
        "promo@deals-blast.example",
        "winner@lottery-now.example",
    }
    assert all(m.size_bytes > 0 for m in page.messages)
    assert all(m.body == "" for m in page.messages)
    # Header fetch must request RFC822.SIZE and BODY.PEEK so mail is not marked read.
    fetch_cmds = [
        cmd
        for cmd in fake.commands
        if cmd[0] == "FETCH" or (cmd[0] == "UID" and cmd[1] == "FETCH")
    ]
    assert fetch_cmds
    assert "RFC822.SIZE" in str(fetch_cmds[0])
    assert "BODY.PEEK" in str(fetch_cmds[0])
    backend.disconnect()


def test_imap_pagination_windows_uids_newest_first():
    fake = FakeIMAP(_messages())
    backend = _backend(fake)
    first = backend.fetch_page(FolderId.SPAM, page_size=2)
    assert [m.msg_id for m in first.messages] == ["10", "9"]
    assert first.cursor.oldest_uid == "9"
    second = backend.fetch_page(FolderId.SPAM, page_size=2, cursor=first.cursor)
    assert [m.msg_id for m in second.messages] == ["8"]
    backend.disconnect()


def test_imap_lazy_body_and_from_search():
    fake = FakeIMAP(_messages())
    backend = _backend(fake)
    body = backend.get_message_body(FolderId.SPAM, "10")
    assert "Buy now" in body
    found = backend.search_all_sender_ids(FolderId.SPAM, "promo@deals-blast.example")
    assert set(found) == {"10", "9"}
    search_cmds = [cmd for cmd in fake.commands if cmd[0] == "UID" and cmd[1] == "SEARCH"]
    assert any('FROM "promo@deals-blast.example"' in str(cmd) for cmd in search_cmds)
    backend.disconnect()


def test_imap_move_to_trash_and_permanent_delete():
    fake = FakeIMAP(_messages())
    backend = _backend(fake)
    trash = backend.delete_ids(FolderId.SPAM, ["8"], DeleteMode.TRASH)
    assert trash.deleted == 1
    remaining = backend.fetch_page(FolderId.SPAM, page_size=10)
    assert "8" not in {m.msg_id for m in remaining.messages}

    fake2 = FakeIMAP(_messages())
    backend2 = _backend(fake2)
    permanent = backend2.delete_ids(FolderId.SPAM, ["10", "9"], DeleteMode.PERMANENT)
    assert permanent.deleted == 2
    leftover = backend2.fetch_page(FolderId.SPAM, page_size=10)
    assert leftover.messages == [] or all(
        m.sender_email != "promo@deals-blast.example" for m in leftover.messages
    )
    backend.disconnect()
    backend2.disconnect()


def test_imap_login_error_is_user_facing():
    fake = FakeIMAP(_messages())
    fake.fail_login = True
    backend = ImapGmailBackend("user@gmail.com", "bad-password-value", imap_factory=lambda: fake)
    with pytest.raises(BackendError):
        backend.connect()
