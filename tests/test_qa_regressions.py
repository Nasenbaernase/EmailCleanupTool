"""Regression tests for the independent QA findings on large-mailbox safety."""

from __future__ import annotations

import json
import os
import stat
from types import SimpleNamespace

import pytest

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


def test_cancel_new_mail_after_first_chunk_advances_only_fetched_prefix(controller):
    fake = FakeIMAP([_imap_msg(i, f"S <s{i}@example.com>") for i in range(1, 6)])
    backend = _backend(fake)
    controller.folder = FolderId.SPAM
    controller.connect(backend)
    controller.page_size = 10
    controller.load_page(resume=False)
    old_newest = int(controller.sync_state().cursor.newest_uid)
    fake.messages.extend(_imap_msg(i, f"New <n{i}@example.com>") for i in range(6, 520))
    fake._rebuild_index()
    fetches = {"n": 0}
    original_uid = fake.uid

    def uid(command, *args):
        if str(command).upper() == "FETCH":
            fetches["n"] += 1
        return original_uid(command, *args)

    fake.uid = uid  # type: ignore[method-assign]
    controller.page_size = 500
    controller.load_page(refresh_new=True, cancelled=lambda: fetches["n"] >= 1)
    newest = int(controller.sync_state().cursor.newest_uid)
    assert newest == old_newest + 400
    assert newest < 519
    cached = controller.cache.known_ids(controller.account_key, "SPAM")
    assert str(old_newest + 401) not in cached
    controller.load_page(refresh_new=True)
    assert str(old_newest + 401) in controller.cache.known_ids(controller.account_key, "SPAM")
    backend.disconnect()


def test_newest_uid_repair_runs_only_once(controller):
    fake = FakeIMAP([_imap_msg(i, f"S <s{i}@example.com>") for i in range(1, 11)])
    backend = _backend(fake)
    controller.folder = FolderId.SPAM
    controller.connect(backend)
    controller.page_size = 10
    controller.load_page(resume=False)
    controller.cache.save_sync_state(
        controller.account_key,
        "SPAM",
        PageCursor(oldest_uid="1", newest_uid="5", complete=False),
        complete=False,
    )
    controller.cache.mark_newest_uid_migrated(controller.account_key, "SPAM")
    controller.load_page(resume=True)
    assert controller.sync_state().cursor.newest_uid == "5"
    backend.disconnect()


def test_max_cached_uid_is_not_scanned_on_every_page(controller):
    fake = FakeIMAP([_imap_msg(i, f"S <s{i}@example.com>") for i in range(1, 31)])
    backend = _backend(fake)
    controller.folder = FolderId.SPAM
    controller.connect(backend)
    controller.page_size = 10
    calls = {"n": 0}
    original = controller.cache.max_cached_uid

    def spy(*args, **kwargs):
        calls["n"] += 1
        return original(*args, **kwargs)

    controller.cache.max_cached_uid = spy  # type: ignore[method-assign]
    controller.preload_until_complete()
    assert calls["n"] <= 1
    backend.disconnect()


def test_new_mail_fallback_takes_lowest_uids_when_highest_is_unknown():
    fake = FakeIMAP([_imap_msg(i, f"S <s{i}@example.com>") for i in range(1, 6)])
    backend = _backend(fake)
    backend._highest_uid = lambda total, mailbox=None: None  # type: ignore[method-assign]
    page = backend.fetch_page(FolderId.SPAM, page_size=2, newer_than_uid="1")
    assert [item.msg_id for item in page.messages] == ["2", "3"]
    backend.disconnect()


def test_uidvalidity_change_during_page_load_aborts():
    fake = FakeIMAP([_imap_msg(i, f"S <s{i}@example.com>") for i in range(1, 4)])
    backend = _backend(fake)
    original_select = fake.select
    selects = {"n": 0}

    def select(mailbox):
        result = original_select(mailbox)
        selects["n"] += 1
        if selects["n"] == 1:
            fake.uidvalidity = 77
        return result

    fake.select = select  # type: ignore[method-assign]
    try:
        backend.fetch_page(FolderId.SPAM, page_size=3)
        raised = False
    except Exception as exc:
        raised = "UIDVALIDITY" in str(exc)
    assert raised
    backend.disconnect()


def test_delete_aborts_when_uidvalidity_changes_before_store():
    fake = FakeIMAP([_imap_msg(1, "A <a@example.com>"), _imap_msg(2, "B <b@example.com>")])
    backend = _backend(fake)
    original_select = fake.select
    selects = {"n": 0}

    def select(mailbox):
        selects["n"] += 1
        if selects["n"] >= 2:
            fake.uidvalidity = 42
        return original_select(mailbox)

    fake.select = select  # type: ignore[method-assign]
    result = backend.delete_ids(
        FolderId.SPAM, ["1"], DeleteMode.TRASH, expected_uidvalidity="1"
    )
    assert result.deleted == 0
    assert any("UIDVALIDITY" in err for err in result.errors)
    assert any(m.uid == 1 and m.folder == "SPAM" for m in fake.messages)
    backend.disconnect()


def test_gmail_trash_step_uses_trash_uidvalidity():
    fake = FakeIMAP(
        [_imap_msg(1, "A <a@example.com>")],
        supports_move=False,
    )
    fake.uidvalidity_by_folder = {"SPAM": 1, "TRASH": 9}
    backend = ImapBackend(
        username="user@example.com",
        password="secret",
        host="imap.gmail.com",
        imap_factory=lambda: fake,
    )
    backend.connect()
    result = backend.delete_ids(
        FolderId.SPAM, ["1"], DeleteMode.PERMANENT, expected_uidvalidity="1"
    )
    assert result.deleted == 1
    backend.disconnect()


def test_legacy_cache_compares_headers_not_just_uid_existence(controller):
    fake = FakeIMAP([_imap_msg(i, f"S <s{i}@example.com>") for i in range(1, 4)])
    backend = _backend(fake)
    controller.folder = FolderId.SPAM
    controller.connect(backend)
    controller.load_page(resume=False)
    with controller.cache._lock:
        controller.cache._conn.execute(
            "UPDATE sync_state SET uidvalidity='' WHERE account_key=? AND folder=?",
            (controller.account_key, "SPAM"),
        )
        controller.cache._conn.commit()
    fake.messages[0].subject = "Different subject"
    controller.load_page(resume=False)
    assert controller.cache.get_sync_state(controller.account_key, "SPAM").uidvalidity == "1"
    subjects = {m.subject for m in controller.cache.list_messages(controller.account_key, "SPAM")}
    assert "Different subject" in subjects
    backend.disconnect()


def test_legacy_cache_transient_error_does_not_wipe(controller):
    fake = FakeIMAP([_imap_msg(i, f"S <s{i}@example.com>") for i in range(1, 4)])
    backend = _backend(fake)
    controller.folder = FolderId.SPAM
    controller.connect(backend)
    controller.load_page(resume=False)
    with controller.cache._lock:
        controller.cache._conn.execute(
            "UPDATE sync_state SET uidvalidity='' WHERE account_key=? AND folder=?",
            (controller.account_key, "SPAM"),
        )
        controller.cache._conn.commit()

    def boom(*_args, **_kwargs):
        raise RuntimeError("temporary network error")

    backend.fetch_headers_for_uids = boom  # type: ignore[method-assign]
    try:
        controller.load_page(resume=False)
        raised = False
    except RuntimeError as exc:
        raised = "left unchanged" in str(exc)
    assert raised
    assert controller.indexed_count() == 3
    backend.disconnect()


def test_uidplus_is_checked_before_copy_to_trash():
    fake = FakeIMAP(
        [_imap_msg(1, "A <a@example.com>")],
        supports_move=False,
        supports_uidplus=False,
    )
    backend = _backend(fake)
    result = backend.delete_ids(FolderId.SPAM, ["1"], DeleteMode.TRASH)
    assert result.deleted == 0
    assert not any(cmd[0] == "UID" and cmd[1] == "COPY" for cmd in fake.commands)
    assert any(m.uid == 1 and m.folder == "SPAM" for m in fake.messages)
    backend.disconnect()


def test_cancelled_sender_search_is_not_cached():
    fake = FakeIMAP([_imap_msg(i, "Alice <alice@example.com>") for i in range(1, 450)])
    backend = _backend(fake)
    calls = {"n": 0}

    def cancelled():
        calls["n"] += 1
        return calls["n"] > 1

    backend.search_sender_ids(FolderId.SPAM, "alice@example.com", cancelled=cancelled)
    assert backend._sender_uid_cache == {}
    found = backend.search_all_sender_ids(FolderId.SPAM, "alice@example.com")
    assert len(found) == 449
    backend.disconnect()


def test_reconcile_rotates_past_the_oldest_window(controller):
    fake = FakeIMAP([_imap_msg(i, f"S <s{i}@example.com>") for i in range(1, 31)])
    backend = _backend(fake)
    controller.folder = FolderId.SPAM
    controller.connect(backend)
    controller.page_size = 40
    controller.load_page(resume=False)
    fake.messages = [m for m in fake.messages if m.uid != 25]
    fake._rebuild_index()
    first = controller.reconcile_missing_messages(limit=10, time_budget_s=0.0001)
    assert first == 0
    assert "25" in controller.cache.known_ids(controller.account_key, "SPAM")
    removed = 0
    for _ in range(4):
        removed += controller.reconcile_missing_messages(limit=10, time_budget_s=0.0001)
    assert removed == 1
    assert "25" not in controller.cache.known_ids(controller.account_key, "SPAM")
    backend.disconnect()


def test_reconcile_unparseable_search_prunes_nothing(controller):
    fake = FakeIMAP([_imap_msg(i, f"S <s{i}@example.com>") for i in range(1, 4)])
    backend = _backend(fake)
    controller.folder = FolderId.SPAM
    controller.connect(backend)
    controller.load_page(resume=False)
    original = fake.uid

    def uid(command, *args):
        if str(command).upper() == "SEARCH":
            return "OK", [b"1 2 nope"]
        return original(command, *args)

    fake.uid = uid  # type: ignore[method-assign]
    removed = controller.reconcile_missing_messages()
    assert removed == 0
    assert controller.indexed_count() == 3
    backend.disconnect()


def test_quoted_sender_rows_are_normalized_on_upgrade(cache_path):
    import sqlite3
    from datetime import datetime, timezone

    from email_cleanup_tool.cache import HeaderCache
    from email_cleanup_tool.models import SpamMessage

    cache = HeaderCache(cache_path)
    cache.upsert_messages(
        "imap:user@example.com",
        "INBOX",
        [
            SpamMessage(
                msg_id="1",
                sender_email="alice.bob@example.com",
                display_name="Alice",
                subject="Hi",
                date=datetime(2026, 12, 20, tzinfo=timezone.utc),
                size_bytes=10,
            )
        ],
    )
    cache.close()
    raw = sqlite3.connect(cache_path)
    raw.execute(
        "UPDATE messages SET sender_email=? WHERE msg_id='1'",
        ('"alice.bob"@example.com',),
    )
    raw.commit()
    raw.close()
    upgraded = HeaderCache(cache_path)
    groups = upgraded.list_senders("imap:user@example.com", "INBOX")
    upgraded.close()
    assert [group.email for group in groups] == ["alice.bob@example.com"]


def test_real_google_credentials_report_scopes(tmp_path):
    credentials = pytest.importorskip("google.oauth2.credentials")
    from email_cleanup_tool.oauth import IMAP_OAUTH_SCOPES, SCOPE_FULL

    path = tmp_path / "token-imap.json"
    path.write_text(
        json.dumps(
            {
                "token": "access",
                "refresh_token": "refresh",
                "token_uri": "https://oauth2.googleapis.com/token",
                "client_id": "id",
                "client_secret": "secret",
                "scopes": list(IMAP_OAUTH_SCOPES),
            }
        ),
        encoding="utf-8",
    )
    creds = credentials.Credentials.from_authorized_user_file(str(path), list(IMAP_OAUTH_SCOPES))
    assert SCOPE_FULL in set(creds.scopes or [])
    assert scopes_satisfied(creds, IMAP_OAUTH_SCOPES) is True


def test_failed_search_does_not_skip_new_mail_or_complete_the_folder(controller):
    fake = FakeIMAP([_imap_msg(i, f"S <s{i}@example.com>") for i in range(1, 6)])
    backend = _backend(fake)
    controller.folder = FolderId.SPAM
    controller.connect(backend)
    controller.page_size = 2
    controller.load_page(resume=False)
    oldest = controller.sync_state().cursor.oldest_uid
    fake.search_returns_no = True
    try:
        controller.load_page(resume=True)
        raised = False
    except Exception:
        raised = True
    assert raised
    assert controller.sync_state().complete is False
    assert controller.sync_state().cursor.oldest_uid == oldest
    fake.search_returns_no = False
    fake.messages.extend(_imap_msg(i, f"N <n{i}@example.com>") for i in range(6, 9))
    fake._rebuild_index()
    controller.cache.save_sync_state(
        controller.account_key,
        "SPAM",
        PageCursor(oldest_uid="1", newest_uid="5", complete=True),
        complete=True,
    )
    fake.search_returns_no = True
    try:
        controller.load_page(refresh_new=True)
        raised_new = False
    except Exception:
        raised_new = True
    assert raised_new
    assert controller.sync_state().cursor.newest_uid == "5"
    backend.disconnect()


def test_legacy_sample_spans_the_uid_range_and_keeps_cache_when_few_are_missing(controller):
    fake = FakeIMAP([_imap_msg(i, f"S <s{i}@example.com>") for i in range(1, 41)])
    backend = _backend(fake)
    controller.folder = FolderId.SPAM
    controller.connect(backend)
    controller.page_size = 50
    controller.load_page(resume=False)
    with controller.cache._lock:
        controller.cache._conn.execute(
            "UPDATE sync_state SET uidvalidity='' WHERE account_key=? AND folder=?",
            (controller.account_key, "SPAM"),
        )
        controller.cache._conn.commit()
    fake.messages = [m for m in fake.messages if m.uid != 1]
    fake._rebuild_index()
    controller.load_page(resume=True)
    assert controller.indexed_count() >= 39
    backend.disconnect()


def test_move_no_without_uidplus_does_not_copy():
    fake = FakeIMAP(
        [_imap_msg(1, "A <a@example.com>")],
        supports_move=True,
        supports_uidplus=False,
    )
    fake.move_returns_no = True
    backend = _backend(fake)
    result = backend.delete_ids(FolderId.SPAM, ["1"], DeleteMode.TRASH)
    assert result.deleted == 0
    assert not any(cmd[0] == "UID" and cmd[1] == "COPY" for cmd in fake.commands)
    assert not any(m.folder == "TRASH" for m in fake.messages)
    backend.disconnect()


def test_uidvalidity_reset_during_refresh_new_keeps_fresh_cursor(controller):
    fake = FakeIMAP([_imap_msg(i, f"S <s{i}@example.com>") for i in range(1, 6)])
    backend = _backend(fake)
    controller.folder = FolderId.SPAM
    controller.connect(backend)
    controller.page_size = 10
    controller.load_page(resume=False)
    fake.uidvalidity = 44
    fake.messages = [_imap_msg(i, f"R <r{i}@example.com>") for i in range(1, 4)]
    fake._rebuild_index()
    controller.load_page(refresh_new=True)
    state = controller.sync_state()
    assert state.cursor.oldest_uid
    assert controller.indexed_count() == 3
    backend.disconnect()


def test_repeated_all_search_sees_newly_arrived_mail(controller):
    fake = FakeIMAP([_imap_msg(1, "Alice <alice@example.com>")])
    backend = _backend(fake)
    controller.folder = FolderId.SPAM
    controller.connect(backend)
    controller.load_page(resume=False)
    first = controller.resolve_delete_ids(["alice@example.com"], DeleteScope.ALL_IN_FOLDER).ids
    assert first == ["1"]
    fake.messages.append(_imap_msg(2, "Alice <alice@example.com>"))
    fake._rebuild_index()
    second = controller.resolve_delete_ids(["alice@example.com"], DeleteScope.ALL_IN_FOLDER).ids
    assert second == ["2", "1"] or second == ["1", "2"]
    backend.disconnect()


def test_garbled_cached_senders_are_dropped_on_upgrade(cache_path):
    import sqlite3
    from datetime import datetime, timezone

    from email_cleanup_tool.cache import HeaderCache
    from email_cleanup_tool.models import SpamMessage

    cache = HeaderCache(cache_path)
    cache.upsert_messages(
        "imap:user@example.com",
        "INBOX",
        [
            SpamMessage(
                msg_id="1",
                sender_email="ok@example.com",
                display_name="Ok",
                subject="Hi",
                date=datetime(2026, 12, 20, tzinfo=timezone.utc),
                size_bytes=10,
            )
        ],
    )
    cache.close()
    raw = sqlite3.connect(cache_path)
    raw.execute("PRAGMA user_version=0")
    raw.execute(
        "UPDATE messages SET sender_email=? WHERE msg_id='1'",
        ("jos\ufffd\ufffd@example.com",),
    )
    raw.commit()
    raw.close()
    upgraded = HeaderCache(cache_path)
    assert upgraded.count_messages("imap:user@example.com", "INBOX") == 0
    upgraded.close()


def test_garbled_subject_is_kept_and_migration_runs_once(cache_path):
    import sqlite3
    from datetime import datetime, timezone

    from email_cleanup_tool.cache import HeaderCache
    from email_cleanup_tool.models import PageCursor, SpamMessage

    cache = HeaderCache(cache_path)
    cache.upsert_messages(
        "imap:user@example.com",
        "INBOX",
        [
            SpamMessage(
                msg_id="1",
                sender_email="ok@example.com",
                display_name="Ok",
                subject="caf\ufffd",
                date=datetime(2026, 12, 20, tzinfo=timezone.utc),
                size_bytes=10,
            )
        ],
    )
    cache.save_sync_state(
        "imap:user@example.com",
        "INBOX",
        PageCursor(oldest_uid="1", newest_uid="1", complete=True),
        complete=True,
    )
    cache.close()
    again = HeaderCache(cache_path)
    assert again.count_messages("imap:user@example.com", "INBOX") == 1
    assert again.get_sync_state("imap:user@example.com", "INBOX").complete is True
    again.close()


def test_international_from_search_uses_utf8_literal():
    fake = FakeIMAP([_imap_msg(1, "Jose <josé@example.com>")])
    backend = _backend(fake)
    found = backend.search_all_sender_ids(FolderId.SPAM, "josé@example.com")
    assert found == ["1"]
    backend.disconnect()


def test_gmail_permanent_delete_checks_uidplus_before_move():
    fake = FakeIMAP([_imap_msg(1, "A <a@example.com>")], supports_uidplus=False)
    backend = ImapBackend(
        username="user@example.com",
        password="secret",
        host="imap.gmail.com",
        imap_factory=lambda: fake,
    )
    backend.connect()
    result = backend.delete_ids(FolderId.SPAM, ["1"], DeleteMode.PERMANENT)
    assert result.deleted == 0
    assert not any(cmd[0] == "UID" and cmd[1] in {"MOVE", "COPY"} for cmd in fake.commands)
    assert any(m.uid == 1 and m.folder == "SPAM" for m in fake.messages)
    backend.disconnect()


def test_delete_uses_the_folder_captured_when_ids_were_resolved(controller):
    spam = FakeIMAP(
        [
            FakeImapMessage(i, "S <s@example.com>", f"Spam {i}", "Sat, 20 Dec 2026 10:00:00 +0000", 100, "b", 1000 + i, "SPAM")
            for i in range(1, 6)
        ]
        + [
            FakeImapMessage(i, "K <keep@example.com>", f"Keep {i}", "Sat, 20 Dec 2026 10:00:00 +0000", 100, "b", 2000 + i, "INBOX")
            for i in range(1, 6)
        ]
    )
    backend = _backend(spam)
    controller.folder = FolderId.SPAM
    controller.connect(backend)
    controller.page_size = 10
    controller.load_page(resume=False)
    resolved = controller.resolve_delete_ids(["s@example.com"], DeleteScope.LOADED)
    controller.folder = FolderId.INBOX
    result = controller.delete_messages(resolved, DeleteMode.TRASH)
    assert result.deleted == 5
    inbox_left = [m for m in spam.messages if m.folder == "INBOX" and not getattr(m, "deleted", False)]
    assert len(inbox_left) == 5
    backend.disconnect()


def test_load_page_keeps_writing_to_the_folder_it_started_in(controller):
    fake = FakeIMAP(
        [_imap_msg(i, f"S <s{i}@example.com>") for i in range(1, 4)]
        + [
            FakeImapMessage(i, "K <keep@example.com>", f"Keep {i}", "Sat, 20 Dec 2026 10:00:00 +0000", 100, "b", 2000 + i, "INBOX")
            for i in range(1, 3)
        ]
    )
    backend = _backend(fake)
    controller.folder = FolderId.SPAM
    controller.connect(backend)
    controller.page_size = 10

    def switch_folder() -> None:
        controller.folder = FolderId.INBOX

    controller.load_page(resume=False, on_saved=switch_folder)
    assert controller.cache.count_messages(controller.account_key, "SPAM") == 3
    assert controller.cache.get_sync_state(controller.account_key, "INBOX").cursor.oldest_uid in (None, "")
    backend.disconnect()


def test_leftover_move_data_does_not_expunge_unrelated_trash_uids():
    fake = FakeIMAP(
        [_imap_msg(1, "S <s@example.com>")]
        + [
            FakeImapMessage(
                5,
                "Other <o@example.com>",
                "Trash 5",
                "Sat, 20 Dec 2026 10:00:00 +0000",
                100,
                "b",
                9005,
                "TRASH",
            )
        ]
    )
    backend = ImapBackend(
        username="user@example.com",
        password="secret",
        host="imap.gmail.com",
        imap_factory=lambda: fake,
    )
    backend.connect()
    result = backend.delete_ids(FolderId.SPAM, ["1"], DeleteMode.PERMANENT)
    assert result.deleted == 1
    trash_left = [m.uid for m in fake.messages if m.folder == "TRASH" and m.gm_msgid == 9005]
    assert trash_left == [5]
    backend.disconnect()


def test_gmail_delete_reports_when_trash_expunge_fails():
    fake = FakeIMAP([_imap_msg(1, "S <s@example.com>")])
    backend = ImapBackend(
        username="user@example.com",
        password="secret",
        host="imap.gmail.com",
        imap_factory=lambda: fake,
    )
    backend.connect()

    def boom(*_args, **_kwargs):
        raise RuntimeError("trash lookup failed")

    backend._trash_uids_for_gmids = boom  # type: ignore[method-assign]
    result = backend.delete_ids(FolderId.SPAM, ["1"], DeleteMode.PERMANENT)
    assert result.deleted == 0
    assert result.moved_ids == ["1"]
    assert any("moved to Trash" in err for err in result.errors)
    backend.disconnect()


def test_legacy_compare_keeps_cache_when_old_sender_was_garbled(controller):
    fake = FakeIMAP([_imap_msg(1, "Jose <josé@example.com>")])
    backend = _backend(fake)
    controller.folder = FolderId.SPAM
    controller.connect(backend)
    controller.load_page(resume=False)
    with controller.cache._lock:
        controller.cache._conn.execute(
            "UPDATE messages SET sender_email=? WHERE msg_id='1'",
            ("jos\ufffd@example.com",),
        )
        controller.cache._conn.execute(
            "UPDATE sync_state SET uidvalidity='' WHERE account_key=? AND folder=?",
            (controller.account_key, "SPAM"),
        )
        controller.cache._conn.commit()
    controller.cache._known_ids.clear()
    controller.load_page(resume=True)
    assert controller.indexed_count() == 1
    backend.disconnect()


def test_delete_uses_backend_captured_at_resolve(controller):
    fake = FakeIMAP([_imap_msg(1, "S <s@example.com>")])
    backend = _backend(fake)
    controller.folder = FolderId.SPAM
    controller.connect(backend)
    controller.load_page(resume=False)
    resolved = controller.resolve_delete_ids(["s@example.com"], DeleteScope.LOADED)
    other = FakeIMAP([_imap_msg(1, "K <keep@example.com>")])
    other_backend = _backend(other)
    controller.backend = other_backend
    result = controller.delete_messages(resolved, DeleteMode.TRASH)
    assert result.deleted == 1
    assert any(m.folder == "TRASH" and m.from_header.endswith("<s@example.com>") for m in fake.messages)
    assert not any(m.folder == "TRASH" for m in other.messages)
    backend.disconnect()
    other_backend.disconnect()


def test_preview_during_delete_does_not_expunge_the_wrong_mailbox():
    fake = FakeIMAP(
        [_imap_msg(1, "S <s@example.com>")]
        + [
            FakeImapMessage(7, "Other <o@example.com>", "Spam 7", "Sat, 20 Dec 2026 10:00:00 +0000", 100, "b", 3007, "SPAM")
        ]
    )
    backend = ImapBackend(
        username="user@example.com",
        password="secret",
        host="imap.gmail.com",
        imap_factory=lambda: fake,
    )
    backend.connect()
    original_store = backend._uid_store_deleted

    def store_after_preview(mailbox, uid_set):
        backend.get_message_body(FolderId.SPAM, "7")
        return original_store(mailbox, uid_set)

    backend._uid_store_deleted = store_after_preview  # type: ignore[method-assign]
    result = backend.delete_ids(FolderId.SPAM, ["1"], DeleteMode.PERMANENT)
    assert result.deleted == 1
    spam_left = [m.uid for m in fake.messages if m.folder == "SPAM" and not getattr(m, "deleted", False)]
    assert 7 in spam_left
    backend.disconnect()


def test_legacy_header_compare_tolerates_subject_whitespace(controller):
    fake = FakeIMAP([_imap_msg(i, f"S <s{i}@example.com>") for i in range(1, 4)])
    backend = _backend(fake)
    controller.folder = FolderId.SPAM
    controller.connect(backend)
    controller.load_page(resume=False)
    with controller.cache._lock:
        controller.cache._conn.execute(
            "UPDATE messages SET subject=? WHERE msg_id='1'",
            ("Msg  1",),
        )
        controller.cache._conn.execute(
            "UPDATE sync_state SET uidvalidity='' WHERE account_key=? AND folder=?",
            (controller.account_key, "SPAM"),
        )
        controller.cache._conn.commit()
    controller.load_page(resume=True)
    assert controller.indexed_count() == 3
    backend.disconnect()


def test_stale_invalid_senders_are_rewritten_once(cache_path):
    import sqlite3
    from datetime import datetime, timezone

    from email_cleanup_tool.cache import HeaderCache
    from email_cleanup_tool.models import SpamMessage

    cache = HeaderCache(cache_path)
    cache.upsert_messages(
        "imap:user@example.com",
        "INBOX",
        [
            SpamMessage(
                msg_id="1",
                sender_email="ok@example.com",
                display_name="Ok",
                subject="Hi",
                date=datetime(2026, 12, 20, tzinfo=timezone.utc),
                size_bytes=10,
            )
        ],
    )
    cache.close()
    raw = sqlite3.connect(cache_path)
    raw.execute("PRAGMA user_version=2")
    raw.execute("UPDATE messages SET sender_email='not' WHERE msg_id='1'")
    raw.commit()
    raw.close()
    upgraded = HeaderCache(cache_path)
    groups = upgraded.list_senders("imap:user@example.com", "INBOX")
    upgraded.close()
    assert [group.email for group in groups] == ["(unknown sender)"]


def test_untrustworthy_sender_is_never_deleted(controller):
    controller.folder = FolderId.SPAM
    controller.connect(DemoBackend())
    try:
        controller.resolve_delete_ids(["(unknown sender)"], DeleteScope.LOADED)
        raised = False
    except RuntimeError as exc:
        raised = "could not be read reliably" in str(exc)
    assert raised


def test_reconcile_covers_more_than_two_thousand_uids_in_one_refresh(controller):
    fake = FakeIMAP([_imap_msg(i, f"S <s{i}@example.com>") for i in range(1, 2501)])
    backend = _backend(fake)
    controller.folder = FolderId.SPAM
    controller.connect(backend)
    controller.page_size = 2500
    controller.load_page(resume=False)
    fake.messages = [m for m in fake.messages if m.uid != 2400]
    fake._rebuild_index()
    removed = controller.reconcile_missing_messages()
    assert removed == 1
    assert "2400" not in controller.cache.known_ids(controller.account_key, "SPAM")
    backend.disconnect()


def test_connection_busy_works_without_rlock_locked():
    fake = FakeIMAP([_imap_msg(1, "S <s@example.com>")])
    backend = ImapBackend(
        username="user@example.com",
        password="secret",
        host="imap.example.com",
        imap_factory=lambda: fake,
    )
    backend.connect()
    assert backend.connection_busy() is False
    with backend._hold_connection():
        assert backend.connection_busy() is True
    assert backend.connection_busy() is False
    backend.disconnect()


def test_trash_lookup_starts_at_recorded_uidnext_and_keeps_trash_selected():
    trash = [
        FakeImapMessage(
            uid,
            "Old <old@example.com>",
            f"Trash {uid}",
            "Sat, 20 Dec 2026 10:00:00 +0000",
            100,
            "old",
            8000 + uid,
            "TRASH",
        )
        for uid in range(10, 40)
    ]
    fake = FakeIMAP([_imap_msg(1, "S <s@example.com>")] + trash)
    backend = ImapBackend(
        username="user@example.com",
        password="secret",
        host="imap.gmail.com",
        imap_factory=lambda: fake,
    )
    backend.connect()
    before = len(fake.commands)
    result = backend.delete_ids(FolderId.SPAM, ["1"], DeleteMode.PERMANENT)
    assert result.deleted == 1
    commands = fake.commands[before:]
    status_trash = [cmd for cmd in commands if cmd[0] == "STATUS" and "Trash" in str(cmd[1])]
    assert status_trash
    searches = [cmd for cmd in commands if cmd[0] == "UID" and cmd[1] == "SEARCH"]
    assert any("UID 40:*" in str(cmd[2]) for cmd in searches)
    assert not any("UID 1:*" in str(cmd[2]) for cmd in searches)
    fetched_old = []
    for cmd in commands:
        if cmd[0] == "UID" and cmd[1] == "FETCH":
            fetched_old.extend(uid for uid in range(10, 40) if str(uid) in str(cmd[2][0]).split(","))
    assert fetched_old == []
    trash_selects = [cmd for cmd in commands if cmd[0] == "SELECT" and "Trash" in str(cmd[1])]
    # One select for the bounded lookup, then one more for UID STORE/EXPUNGE.
    assert len(trash_selects) == 2
    fetch_indexes = [i for i, cmd in enumerate(commands) if cmd[0] == "UID" and cmd[1] == "FETCH" and cmd[2][0] == "40"]
    assert fetch_indexes
    between = commands[fetch_indexes[0] - 1 : fetch_indexes[0] + 1]
    assert not any(cmd[0] == "SELECT" for cmd in between)
    backend.disconnect()


def test_partial_gm_ids_do_not_move_unread_messages():
    fake = FakeIMAP(
        [_imap_msg(1, "S <s@example.com>"), _imap_msg(2, "S <s@example.com>")]
    )
    fake.omit_gm_msgid = {2}
    backend = ImapBackend(
        username="user@example.com",
        password="secret",
        host="imap.gmail.com",
        imap_factory=lambda: fake,
    )
    backend.connect()
    result = backend.delete_ids(FolderId.SPAM, ["1", "2"], DeleteMode.PERMANENT)
    assert result.deleted == 1
    assert result.deleted_ids == ["1"]
    assert any(m.uid == 2 and m.folder == "SPAM" for m in fake.messages)
    assert not any(m.folder == "TRASH" and m.gm_msgid == 1002 for m in fake.messages)
    backend.disconnect()


def test_partial_trash_match_reports_messages_remaining_in_trash():
    fake = FakeIMAP([_imap_msg(1, "S <s@example.com>"), _imap_msg(2, "S <s@example.com>")])
    backend = ImapBackend(
        username="user@example.com",
        password="secret",
        host="imap.gmail.com",
        imap_factory=lambda: fake,
    )
    backend.connect()
    original = backend._move_to_trash

    def move_then_hide(mailbox, trash, uids):
        original(mailbox, trash, uids)
        for message in fake.messages:
            if message.folder == "TRASH" and message.gm_msgid == 1002:
                message.gm_msgid = 1

    backend._move_to_trash = move_then_hide  # type: ignore[method-assign]
    result = backend.delete_ids(FolderId.SPAM, ["1", "2"], DeleteMode.PERMANENT)
    assert result.deleted == 1
    assert result.deleted_ids == ["1"]
    assert result.moved_ids == ["2"]
    assert any("remain in Trash" in err for err in result.errors)
    backend.disconnect()


def test_failed_connect_does_not_permanently_disable_the_backend():
    fake = FakeIMAP([_imap_msg(1, "S <s@example.com>")])
    fake.fail_login = True
    backend = ImapBackend(
        username="user@example.com",
        password="secret",
        host="imap.example.com",
        imap_factory=lambda: fake,
    )
    with pytest.raises(Exception):
        backend.connect()
    assert backend._closing is False
    fake.fail_login = False
    backend.connect()
    assert backend.is_connected()
    backend.disconnect()
    assert backend._closing is True
    with pytest.raises(Exception):
        backend._reconnect()


def test_token_write_does_not_leave_world_readable_temp(tmp_path):
    from email_cleanup_tool.oauth import _write_token

    path = tmp_path / "token-imap.json"
    leftover = tmp_path / "token-imap.json.tmp"
    leftover.write_text("old", encoding="utf-8")
    os.chmod(leftover, 0o644)
    _write_token(path, SimpleNamespace(to_json=lambda: '{"token":"x"}'))
    leftovers = list(tmp_path.glob("*.tmp"))
    assert leftovers == []
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
