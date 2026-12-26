"""Testable helpers for server-side search strings and delete batching.

These functions keep Gmail API / IMAP query construction in one place so unit
tests can assert the exact `q=`, label scope, `UID SEARCH FROM`, and chunk sizes
without talking to the network.
"""

from __future__ import annotations

from typing import Iterable, Iterator, Sequence

from .models import FolderId

# Gmail API batchModify / batchDelete accept at most 1,000 IDs per request.
GMAIL_DELETE_BATCH = 1000
# IMAP UID sets are kept smaller so a single STORE/COPY command stays reliable.
IMAP_DELETE_BATCH = 100
IMAP_FETCH_CHUNK = 80


def gmail_from_query(sender_email: str) -> str:
    """Build the Gmail search query that matches one normalized sender."""
    address = (sender_email or "").strip()
    return f"from:{address}"


def gmail_list_kwargs(
    folder: FolderId | str,
    *,
    sender_email: str | None = None,
    page_token: str | None = None,
    page_size: int = 500,
) -> dict:
    """Keyword arguments for ``users.messages.list`` scoped to one folder.

    When ``sender_email`` is set, the list is further restricted with
    ``q="from:<email>"`` so a 500,000-message Inbox never has to be downloaded
    just to wipe one sender.
    """
    label = folder.value if isinstance(folder, FolderId) else str(folder)
    kwargs: dict = {
        "userId": "me",
        "labelIds": [label],
        "maxResults": max(1, min(int(page_size), 500)),
    }
    if sender_email:
        kwargs["q"] = gmail_from_query(sender_email)
    if page_token:
        kwargs["pageToken"] = page_token
    return kwargs


def gmail_trash_modify_body(msg_ids: Sequence[str], folder: FolderId | str) -> dict:
    """Body for ``batchModify`` that moves messages to Trash."""
    label = folder.value if isinstance(folder, FolderId) else str(folder)
    return {
        "ids": list(msg_ids),
        "addLabelIds": ["TRASH"],
        "removeLabelIds": [label],
    }


def gmail_permanent_delete_body(msg_ids: Sequence[str]) -> dict:
    """Body for ``batchDelete`` (requires the full ``https://mail.google.com/`` scope)."""
    return {"ids": list(msg_ids)}


def imap_from_search(sender_email: str) -> str:
    """IMAP ``UID SEARCH`` criteria for one sender address."""
    quoted = (sender_email or "").replace('"', "").strip()
    return f'FROM "{quoted}"'


def chunk_ids(msg_ids: Sequence[str] | Iterable[str], size: int) -> Iterator[list[str]]:
    """Yield stable, de-duplicated ID batches of at most ``size`` items."""
    unique = list(dict.fromkeys(str(item) for item in msg_ids))
    batch_size = max(1, int(size))
    for start in range(0, len(unique), batch_size):
        yield unique[start : start + batch_size]
