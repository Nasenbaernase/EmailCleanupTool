"""GmailApiBackend with a mocked API client. Live OAuth is not required."""

import pytest

from email_cleanup_tool.backends.base import MissingOAuthDependencies
from email_cleanup_tool.backends import gmail_api
from email_cleanup_tool.backends.gmail_api import GmailApiBackend, SCOPE_FULL, SCOPE_MODIFY
from email_cleanup_tool.models import DeleteMode, FolderId
from tests.fakes import FakeGmailService, gmail_message


def _service():
    messages = [
        gmail_message("m1", "Deals Blast <Promo@Deals-Blast.example>", "Sale", "Sat, 20 Dec 2026 10:00:00 +0000", 42000),
        gmail_message("m2", "promo@deals-blast.example", "Cart", "Fri, 19 Dec 2026 10:00:00 +0000", 38000),
        gmail_message("m3", "Prize <winner@lottery-now.example>", "You won", "Thu, 18 Dec 2026 10:00:00 +0000", 64000),
        gmail_message("m4", "Friend <friend@example.com>", "Hello", "Wed, 17 Dec 2026 10:00:00 +0000", 5000, label="INBOX"),
    ]
    return FakeGmailService(messages)


def test_gmail_api_lists_spam_metadata_and_size_estimate():
    service = _service()
    backend = GmailApiBackend(service=service)
    backend.connect()
    page = backend.fetch_page(FolderId.SPAM, page_size=10)
    assert len(page.messages) == 3
    assert page.messages[0].size_bytes == 42000
    assert page.messages[0].sender_email == "promo@deals-blast.example"
    assert all(call.get("format") == "metadata" for call in service.get_calls)
    assert all(call.get("metadataHeaders") == ["From", "Subject", "Date"] for call in service.get_calls)
    assert service.list_calls[0]["labelIds"] == ["SPAM"]
    backend.disconnect()


def test_gmail_api_pagination_uses_page_token():
    service = _service()
    backend = GmailApiBackend(service=service)
    backend.connect()
    first = backend.fetch_page(FolderId.SPAM, page_size=2)
    assert len(first.messages) == 2
    assert first.cursor.token
    second = backend.fetch_page(FolderId.SPAM, page_size=2, cursor=first.cursor)
    assert len(second.messages) == 1
    assert any(call.get("pageToken") for call in service.list_calls)
    backend.disconnect()


def test_gmail_api_lazy_full_body():
    service = _service()
    backend = GmailApiBackend(service=service)
    backend.connect()
    body = backend.get_message_body(FolderId.SPAM, "m1")
    assert "Hello" in body
    assert any(call.get("format") == "full" for call in service.get_calls)
    backend.disconnect()


def test_gmail_api_sender_search_and_batch_trash_vs_permanent():
    service = _service()
    backend = GmailApiBackend(service=service)
    backend.connect()
    ids = backend.search_all_sender_ids(FolderId.SPAM, "promo@deals-blast.example")
    assert set(ids) == {"m1", "m2"}
    search_calls = [call for call in service.list_calls if call.get("q")]
    assert search_calls
    assert search_calls[0]["q"] == "from:promo@deals-blast.example"
    assert search_calls[0]["labelIds"] == ["SPAM"]

    trash = backend.delete_ids(FolderId.SPAM, ids, DeleteMode.TRASH)
    assert trash.deleted == 2
    assert service.modify_calls
    body = service.modify_calls[0]["body"]
    assert body["addLabelIds"] == ["TRASH"]
    assert set(body["ids"]) == {"m1", "m2"}

    service2 = _service()
    backend2 = GmailApiBackend(service=service2)
    backend2.connect()
    permanent = backend2.delete_ids(FolderId.SPAM, ["m3"], DeleteMode.PERMANENT)
    assert permanent.deleted == 1
    assert service2.delete_calls
    assert service2.delete_calls[0]["body"]["ids"] == ["m3"]
    backend.disconnect()
    backend2.disconnect()


def test_gmail_api_chunks_deletes_at_1000():
    messages = [
        gmail_message(f"id{i}", "spam@example.com", "x", "Sat, 20 Dec 2026 10:00:00 +0000", 1000)
        for i in range(1005)
    ]
    service = FakeGmailService(messages)
    backend = GmailApiBackend(service=service)
    backend.connect()
    ids = [f"id{i}" for i in range(1005)]
    result = backend.delete_ids(FolderId.SPAM, ids, DeleteMode.TRASH)
    assert result.deleted == 1005
    assert len(service.modify_calls) == 2
    assert len(service.modify_calls[0]["body"]["ids"]) == 1000
    assert len(service.modify_calls[1]["body"]["ids"]) == 5
    backend.disconnect()


def test_missing_oauth_packages_raise_friendly_error(monkeypatch, tmp_path):
    monkeypatch.setattr(gmail_api, "oauth_packages_available", lambda: False)
    creds = tmp_path / "credentials.json"
    creds.write_text("{}", encoding="utf-8")
    backend = GmailApiBackend(credentials_path=str(creds))
    with pytest.raises(MissingOAuthDependencies) as exc:
        backend.connect()
    assert "requirements-oauth.txt" in str(exc.value)


def test_scopes_document_modify_vs_full_mail():
    assert SCOPE_MODIFY.endswith("gmail.modify")
    assert SCOPE_FULL == "https://mail.google.com/"
