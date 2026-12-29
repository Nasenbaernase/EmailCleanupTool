"""IMAP search strings and delete chunking."""

from email_cleanup_tool.queries import IMAP_DELETE_BATCH, IMAP_FETCH_CHUNK, chunk_ids, imap_from_search


def test_imap_from_search_and_chunking():
    assert imap_from_search("promo@deals-blast.example") == 'FROM "promo@deals-blast.example"'
    assert imap_from_search('bad"addr@example.com') == 'FROM "bad\\"addr@example.com"'
    ids = [str(i) for i in range(250)]
    imap_batches = list(chunk_ids(ids, IMAP_DELETE_BATCH))
    assert IMAP_DELETE_BATCH == 100
    assert IMAP_FETCH_CHUNK == 400
    assert [len(batch) for batch in imap_batches] == [100, 100, 50]
    # Duplicates are removed before chunking.
    assert list(chunk_ids(["a", "a", "b"], 10)) == [["a", "b"]]
