"""DemoBackend listing, pagination, lazy bodies, sizes, and bulk deletion."""

from email_cleanup_tool.backends.demo import DemoBackend
from email_cleanup_tool.grouping import group_messages_by_sender
from email_cleanup_tool.models import DeleteMode, FolderId


def test_demo_spam_dataset_has_mixed_case_senders_and_sizes():
    backend = DemoBackend()
    backend.connect()
    page = backend.fetch_page(FolderId.SPAM, page_size=500)
    assert 25 <= len(page.messages) <= 40
    groups = group_messages_by_sender(page.messages)
    assert 8 <= len(groups) <= 10
    emails = {g.email for g in groups}
    assert "promo@deals-blast.example" in emails
    deals = next(g for g in groups if g.email == "promo@deals-blast.example")
    assert deals.count >= 5
    assert len(deals.display_names) >= 2
    assert all(8 * 1024 <= m.size_bytes <= 850 * 1024 for m in page.messages)
    backend.disconnect()


def test_demo_pagination_and_lazy_body():
    backend = DemoBackend()
    backend.connect()
    first = backend.fetch_page(FolderId.SPAM, page_size=10)
    assert len(first.messages) == 10
    assert first.cursor.complete is False
    assert all(m.body == "" and m.body_loaded is False for m in first.messages)
    second = backend.fetch_page(FolderId.SPAM, page_size=10, cursor=first.cursor)
    assert second.messages[0].msg_id != first.messages[0].msg_id
    body = backend.get_message_body(FolderId.SPAM, first.messages[0].msg_id)
    assert body
    backend.disconnect()


def test_demo_inbox_folder_and_server_side_sender_search():
    backend = DemoBackend()
    backend.connect()
    inbox = backend.fetch_page(FolderId.INBOX, page_size=50)
    assert inbox.messages
    ids = backend.search_all_sender_ids(FolderId.INBOX, "promo@deals-blast.example")
    assert len(ids) >= 2
    backend.disconnect()


def test_demo_bulk_delete_removes_only_requested_ids():
    backend = DemoBackend()
    backend.connect()
    page = backend.fetch_page(FolderId.SPAM, page_size=500)
    target = [m.msg_id for m in page.messages if m.sender_email == "promo@deals-blast.example"]
    result = backend.delete_ids(FolderId.SPAM, target, DeleteMode.TRASH)
    assert result.deleted == len(target)
    assert result.freed_bytes > 0
    remaining = backend.fetch_page(FolderId.SPAM, page_size=500)
    leftover = [m for m in remaining.messages if m.sender_email == "promo@deals-blast.example"]
    assert leftover == []
    backend.disconnect()
