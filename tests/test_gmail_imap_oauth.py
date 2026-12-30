"""Gmail IMAP + Google sign-in with mocked IMAP and token provider."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from email_cleanup_tool.backends.base import BackendError
from email_cleanup_tool.backends.gmail_imap import GmailImapOAuthBackend
from email_cleanup_tool.backends.imap import compact_uid_set
from email_cleanup_tool.controller import SpamCleanerController
from email_cleanup_tool.models import DeleteMode, FolderId, SpamMessage
from email_cleanup_tool.oauth import SCOPE_FULL, xoauth2_bytes
from tests.fakes import FakeIMAP, FakeImapMessage


def _messages(count: int = 3) -> list[FakeImapMessage]:
    rows = []
    for i in range(count, 0, -1):
        rows.append(
            FakeImapMessage(
                uid=i,
                from_header=f"Sender <s{i}@example.com>",
                subject=f"Msg {i}",
                date="Sat, 20 Dec 2026 10:00:00 +0000",
                size=1000 + i,
                body="body",
                gm_msgid=5000 + i,
            )
        )
    return rows


def _backend(fake: FakeIMAP) -> GmailImapOAuthBackend:
    backend = GmailImapOAuthBackend(
        imap_factory=lambda: fake,
        token_provider=lambda: ("user@gmail.com", "ya29.fake-token"),
    )
    backend.connect()
    return backend


def test_gmail_imap_oauth_uses_xoauth2_not_password():
    fake = FakeIMAP(_messages())
    backend = _backend(fake)
    assert fake.logged_in
    assert fake.authenticated_as == "user@gmail.com"
    auth_cmds = [cmd for cmd in fake.commands if cmd[0] == "AUTHENTICATE"]
    assert auth_cmds
    assert auth_cmds[0][1] == "XOAUTH2"
    assert auth_cmds[0][2] == xoauth2_bytes("user@gmail.com", "ya29.fake-token")
    assert not any(cmd[0] == "LOGIN" for cmd in fake.commands)
    assert backend.account_key() == "imap:imap.gmail.com:user@gmail.com"
    backend.disconnect()


def test_first_page_uses_sequence_fetch_instead_of_search_all():
    fake = FakeIMAP(_messages(5))
    backend = _backend(fake)
    page = backend.fetch_page(FolderId.SPAM, page_size=2)
    assert [m.msg_id for m in page.messages] == ["5", "4"]
    assert any(cmd[0] == "FETCH" for cmd in fake.commands)
    search_all = [
        cmd
        for cmd in fake.commands
        if cmd[0] == "UID" and cmd[1] == "SEARCH" and "ALL" in str(cmd)
    ]
    assert search_all == []
    backend.disconnect()


def test_reconnect_after_dropped_connection():
    fake = FakeIMAP(_messages(3))
    backend = _backend(fake)
    fake.drop_after_commands = fake._command_count + 1
    page = backend.fetch_page(FolderId.SPAM, page_size=3)
    assert len(page.messages) == 3
    assert fake.logged_in
    backend.disconnect()


def test_permanent_delete_needs_no_second_consent():
    fake = FakeIMAP(_messages(2))
    backend = _backend(fake)
    result = backend.delete_ids(FolderId.SPAM, ["2"], DeleteMode.PERMANENT)
    assert result.deleted == 1
    backend.disconnect()


def test_compact_uid_ranges():
    assert compact_uid_set([1, 2, 3, 5, 7, 8]) == "1:3,5,7:8"


def test_incremental_cache_saves_before_page_finishes(cache_path):
    fake = FakeIMAP(_messages(6))
    controller = SpamCleanerController(cache_path=cache_path)
    controller.folder = FolderId.SPAM
    controller.page_size = 4
    controller.connect(
        GmailImapOAuthBackend(
            imap_factory=lambda: fake,
            token_provider=lambda: ("user@gmail.com", "ya29.fake-token"),
        )
    )
    snapshots: list[int] = []

    def on_saved():
        snapshots.append(controller.indexed_count())

    loaded = controller.load_page(resume=False, on_saved=on_saved)
    assert loaded == 4
    assert snapshots
    assert snapshots[0] >= 1
    assert controller.indexed_count() == 4
    controller.close()


def test_resume_after_partial_index_does_not_skip_or_refetch(cache_path):
    fake = FakeIMAP(_messages(6))
    controller = SpamCleanerController(cache_path=cache_path)
    controller.folder = FolderId.SPAM
    controller.page_size = 3
    controller.connect(
        GmailImapOAuthBackend(
            imap_factory=lambda: fake,
            token_provider=lambda: ("user@gmail.com", "ya29.fake-token"),
        )
    )
    first = controller.load_page(resume=False)
    assert first == 3
    cached = {m.msg_id for m in controller.cached_messages(limit=None)}
    assert cached == {"6", "5", "4"}
    second = controller.load_page(resume=True)
    assert second == 3
    all_ids = {m.msg_id for m in controller.cached_messages(limit=None)}
    assert all_ids == {"6", "5", "4", "3", "2", "1"}
    controller.close()


def test_old_gmail_api_cache_rows_are_not_mixed_into_imap_deletes(cache_path):
    cache_controller = SpamCleanerController(cache_path=cache_path)
    cache_controller.cache.upsert_messages(
        "gmail-api:user@gmail.com",
        FolderId.SPAM.value,
        [
            SpamMessage(
                msg_id="1a29a6e091aaf80c",
                sender_email="promo@deals-blast.example",
                display_name="Deals",
                subject="Sale",
                date=None,
                size_bytes=10,
            )
        ],
    )
    fake = FakeIMAP(_messages(2))
    cache_controller.folder = FolderId.SPAM
    cache_controller.connect(
        GmailImapOAuthBackend(
            imap_factory=lambda: fake,
            token_provider=lambda: ("user@gmail.com", "ya29.fake-token"),
        )
    )
    cache_controller.load_page(resume=False)
    ids = cache_controller.loaded_ids_for_senders(["s2@example.com", "promo@deals-blast.example"])
    assert "1a29a6e091aaf80c" not in ids
    cache_controller.close()


def test_connect_error_includes_cause_without_token():
    class BoomIMAP(FakeIMAP):
        def authenticate(self, mechanism, authobject):
            raise RuntimeError("AUTHENTICATE failed for ya29.secret-token-value")

    fake = BoomIMAP(_messages())
    backend = GmailImapOAuthBackend(
        imap_factory=lambda: fake,
        token_provider=lambda: ("user@gmail.com", "ya29.fake-token"),
    )
    try:
        backend.connect()
        raise AssertionError("connect should fail")
    except BackendError as exc:
        text = str(exc)
        assert "AUTHENTICATE failed" in text
        assert "ya29.secret-token-value" not in text
        assert "IMAP always on" in text
        assert "Enable IMAP" not in text


def test_near_expiry_refresh_closes_old_socket_and_does_not_loop(monkeypatch):
    sockets: list[FakeIMAP] = []

    def factory():
        fake = FakeIMAP(_messages(3))
        sockets.append(fake)
        return fake

    class Creds:
        def __init__(self):
            self.valid = True
            self.expired = False
            self.token = "old-access"
            self.refresh_token = "refresh"
            self.scopes = [SCOPE_FULL]
            self.expiry = datetime.now(timezone.utc) + timedelta(seconds=30)
            self.id_token = ""
            self.refresh_calls = 0

        def refresh(self, _request):
            self.refresh_calls += 1
            self.token = "new-access"
            self.expiry = datetime.now(timezone.utc) + timedelta(hours=1)
            self.valid = True

        def to_json(self):
            return "{}"

    creds = Creds()
    creds.expiry = datetime.now(timezone.utc) + timedelta(hours=1)
    backend = GmailImapOAuthBackend(
        imap_factory=factory,
        creds=creds,
        email_address="user@gmail.com",
        token_path="/tmp/email-cleanup-near-expiry-token.json",
    )
    monkeypatch.setattr(
        "email_cleanup_tool.backends.gmail_imap.refresh_credentials",
        lambda current, _path: current.refresh(None) or current,
    )
    backend.connect()
    first = sockets[0]
    creds.expiry = datetime.now(timezone.utc) + timedelta(seconds=30)
    backend.fetch_page(FolderId.SPAM, page_size=1)
    assert creds.refresh_calls == 1
    assert creds.token == "new-access"
    assert len(sockets) == 2
    assert first.logged_in is False
    backend.fetch_page(FolderId.SPAM, page_size=1)
    assert creds.refresh_calls == 1
    assert len(sockets) == 2
    backend.disconnect()
