"""Batch-delete query construction and chunking."""

from email_cleanup_tool.models import FolderId
from email_cleanup_tool.queries import (
    GMAIL_DELETE_BATCH,
    IMAP_DELETE_BATCH,
    chunk_ids,
    gmail_from_query,
    gmail_list_kwargs,
    gmail_permanent_delete_body,
    gmail_trash_modify_body,
    imap_from_search,
)


def test_gmail_sender_search_is_scoped_to_label_and_from_query():
    kwargs = gmail_list_kwargs(FolderId.INBOX, sender_email="promo@deals-blast.example", page_size=500)
    assert kwargs["labelIds"] == ["INBOX"]
    assert kwargs["q"] == "from:promo@deals-blast.example"
    assert kwargs["userId"] == "me"
    spam = gmail_list_kwargs(FolderId.SPAM, page_token="abc")
    assert spam["labelIds"] == ["SPAM"]
    assert "q" not in spam
    assert spam["pageToken"] == "abc"
    assert gmail_from_query("Winner@Lottery.example") == "from:Winner@Lottery.example"


def test_gmail_trash_vs_permanent_bodies():
    trash = gmail_trash_modify_body(["m1", "m2"], FolderId.SPAM)
    assert trash["addLabelIds"] == ["TRASH"]
    assert trash["removeLabelIds"] == ["SPAM"]
    assert trash["ids"] == ["m1", "m2"]
    permanent = gmail_permanent_delete_body(["m1", "m2"])
    assert permanent == {"ids": ["m1", "m2"]}


def test_imap_from_search_and_chunking():
    assert imap_from_search('promo@deals-blast.example') == 'FROM "promo@deals-blast.example"'
    assert imap_from_search('bad"addr@example.com') == 'FROM "badaddr@example.com"'
    ids = [str(i) for i in range(2505)]
    gmail_batches = list(chunk_ids(ids, GMAIL_DELETE_BATCH))
    assert GMAIL_DELETE_BATCH == 1000
    assert [len(batch) for batch in gmail_batches] == [1000, 1000, 505]
    imap_batches = list(chunk_ids(ids[:250], IMAP_DELETE_BATCH))
    assert IMAP_DELETE_BATCH == 100
    assert [len(batch) for batch in imap_batches] == [100, 100, 50]
    # Duplicates are removed before chunking.
    assert list(chunk_ids(["a", "a", "b"], 10)) == [["a", "b"]]
