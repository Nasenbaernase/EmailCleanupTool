"""Regression tests for the independent QA findings on large-mailbox safety."""

from __future__ import annotations

import os
import stat
from types import SimpleNamespace

from email_cleanup_tool.backends.demo import DemoBackend
from email_cleanup_tool.backends.imap import ImapBackend, discover_special_folders
from email_cleanup_tool.controller import SpamCleanerController
from email_cleanup_tool.headers import format_size_mb, normalize_email
from email_cleanup_tool.models import DeleteMode, DeleteScope, FolderId, PageCursor
from email_cleanup_tool.oauth import SCOPE_FULL, scopes_satisfied, token_has_full_mail_scope
from tests.fakes import FakeIMAP, FakeImapMessage


def _imap_msg(uid: int, from_header: str, folder: str = "SPAM") -> FakeImapMessage:
    return FakeImapMessage(
        uid=uid,
        from_header=from_header,
        subject=f"Msg {uid}",
        date="Sat, 20 Dec 2026 10:00:00 +0000",
        size=2048,
        body="body",
        gm_msgid=1000 + uid,
        folder=folder,
    )


def _backend(fake: FakeIMAP) -> ImapBackend:
    backend = ImapBackend(
        username="user@example.com",
        password="secret",
        host="imap.example.com",
        imap_factory=lambda: fake,
    )
    backend.connect()
    return backend


def test_from_search_deletes_only_exact_parsed_sender():
    fake = FakeIMAP(
        [
            _imap_msg(1, "Alice <alice@example.com>"),
            _imap_msg(2, "Malice <malice@example.com>"),
            _imap_msg(3, "Spam <spam-alice@example.com>"),
            _imap_msg(4, "Evil <alice@example.com.evil.org>"),
            _imap_msg(5, '"alice@example.com" <bob@example.com>'),
        ]
    )
    backend = _backend(fake)
    found = backend.search_all_sender_ids(FolderId.SPAM, "alice@example.com")
    assert found == ["1"]
    backend.disconnect()


def test_uidvalidity_change_resets_folder_cache_and_blocks_stale_delete(controller):
    fake = FakeIMAP([_imap_msg(i, f"S <s{i}@example.com>") for i in range(1, 4)])
    backend = _backend(fake)
    controller.folder = FolderId.SPAM
    controller.connect(backend)
    controller.page_size = 10
    controller.load_page(resume=False)
    assert controller.indexed_count() == 3
    fake.uidvalidity = 99
    fake.messages = [_imap_msg(10, "S <s10@example.com>")]
    fake._rebuild_index()
    try:
        controller.delete_messages(["3"], DeleteMode.TRASH)
        raised = False
    except RuntimeError as exc:
        raised = "UIDVALIDITY" in str(exc)
    assert raised
    controller.load_page(resume=False)
    assert controller.indexed_count() == 1
    assert "10" in controller.cache.known_ids(controller.account_key, "SPAM")
    backend.disconnect()


def test_new_mail_refresh_advances_contiguously(controller):
    fake = FakeIMAP([_imap_msg(i, f"S <s{i}@example.com>") for i in range(1, 6)])
    backend = _backend(fake)
    controller.folder = FolderId.SPAM
    controller.connect(backend)
    controller.page_size = 2
    controller.load_page(resume=False)
    first_newest = controller.sync_state().cursor.newest_uid
    fake.messages.extend(_imap_msg(i, f"S <s{i}@example.com>") for i in range(6, 11))
    fake._rebuild_index()
    controller.cache.save_sync_state(
        controller.account_key,
        "SPAM",
        PageCursor(oldest_uid="1", newest_uid=first_newest, complete=True),
        complete=True,
    )
    controller.page_size = 2
    controller.load_page(refresh_new=True)
    cached = controller.cache.known_ids(controller.account_key, "SPAM")
    # Contiguous from the old high-water mark, not a jump to the newest UIDs only.
    assert str(int(first_newest) + 1) in cached
    newest = int(controller.sync_state().cursor.newest_uid)
    assert newest < 10
    backend.disconnect()


def test_cancel_new_mail_does_not_skip_unfetched_uids(controller):
    fake = FakeIMAP([_imap_msg(i, f"S <s{i}@example.com>") for i in range(1, 4)])
    backend = _backend(fake)
    controller.folder = FolderId.SPAM
    controller.connect(backend)
    controller.page_size = 10
    controller.load_page(resume=False)
    fake.messages.extend(_imap_msg(i, f"New <n{i}@example.com>") for i in range(4, 8))
    fake._rebuild_index()
    old_newest = controller.sync_state().cursor.newest_uid
    controller.page_size = 10
    controller.load_page(refresh_new=True, cancelled=lambda: True)
    assert controller.sync_state().cursor.newest_uid == old_newest
    backend.disconnect()


def test_newest_uid_does_not_regress_when_paging_backwards(controller):
    fake = FakeIMAP([_imap_msg(i, f"S <s{i}@example.com>") for i in range(1, 8)])
    backend = _backend(fake)
    controller.folder = FolderId.SPAM
    controller.connect(backend)
    controller.page_size = 3
    controller.load_page(resume=False)
    top = controller.sync_state().cursor.newest_uid
    controller.load_page(resume=True)
    assert controller.sync_state().cursor.newest_uid == top
    backend.disconnect()


def test_folder_wide_expunge_is_never_used():
    fake = FakeIMAP([_imap_msg(1, "A <a@example.com>"), _imap_msg(2, "B <b@example.com>")], supports_move=False)
    fake.messages[1].deleted = True
    backend = _backend(fake)
    backend.delete_ids(FolderId.SPAM, ["1"], DeleteMode.PERMANENT)
    assert not any(cmd[0] == "EXPUNGE" for cmd in fake.commands)
    leftover = [m.uid for m in fake.messages if m.uid == 2]
    assert leftover == [2]
    backend.disconnect()


def test_cancel_first_page_keeps_oldest_uid():
    fake = FakeIMAP([_imap_msg(i, f"S <s{i}@example.com>") for i in range(1, 6)])
    backend = _backend(fake)
    calls = {"n": 0}

    def cancelled():
        calls["n"] += 1
        return calls["n"] > 1

    page = backend.fetch_page(FolderId.SPAM, page_size=5, cancelled=cancelled)
    assert page.cursor.oldest_uid
    backend.disconnect()


def test_refresh_reconcile_removes_only_confirmed_missing_ids(controller):
    fake = FakeIMAP([_imap_msg(i, f"S <s{i}@example.com>") for i in range(1, 4)])
    backend = _backend(fake)
    controller.folder = FolderId.SPAM
    controller.connect(backend)
    controller.load_page(resume=False)
    fake.messages = [m for m in fake.messages if m.uid != 2]
    fake._rebuild_index()
    removed = controller.reconcile_missing_messages()
    assert removed == 1
    assert "2" not in controller.cache.known_ids(controller.account_key, "SPAM")
    backend.disconnect()


def test_missing_trash_folder_is_not_guessed():
    found = discover_special_folders([b'(\\HasNoChildren) "/" "INBOX"'])
    assert found["trash"] == ""


def test_quoted_local_part_matches_unquoted_address():
    assert normalize_email('"alice.bob"@example.com') == normalize_email("alice.bob@example.com")


def test_small_sizes_are_not_shown_as_zero_mb():
    assert format_size_mb(800) != "0.00 MB"


def test_empty_oauth_scopes_are_rejected():
    creds = SimpleNamespace(scopes=[])
    assert scopes_satisfied(creds, [SCOPE_FULL]) is False
    assert token_has_full_mail_scope(creds) is False


def test_token_file_is_owner_only(tmp_path):
    from email_cleanup_tool.oauth import _write_token

    path = tmp_path / "token-imap.json"
    _write_token(path, SimpleNamespace(to_json=lambda: '{"token":"x"}'))
    mode = stat.S_IMODE(path.stat().st_mode)
    if os.name != "nt":
        assert mode == 0o600


def test_refresh_still_loads_older_mail_until_complete(controller):
    controller.folder = FolderId.SPAM
    controller.connect(DemoBackend())
    controller.page_size = 5
    controller.load_page(resume=False)
    assert controller.sync_state().complete is False
    controller.load_page(resume=True)
    assert controller.indexed_count() == 10
