"""Testable helpers for IMAP search strings and delete batching.

These functions keep IMAP query construction in one place so unit tests can
assert ``UID SEARCH FROM`` and chunk sizes without talking to the network.
"""

from __future__ import annotations

from typing import Iterable, Iterator, Sequence

# IMAP UID sets are kept smaller so a single STORE/COPY command stays reliable.
IMAP_DELETE_BATCH = 100
# Header-only FETCH chunks. 400 UIDs keeps each command modest while cutting
# round trips versus the old 80-UID batches on large Gmail mailboxes.
IMAP_FETCH_CHUNK = 400
# Later IMAP pages search a bounded UID window instead of every remaining UID.
# The span grows when UIDs are sparse, but stays small enough that one SEARCH
# response cannot approach imaplib's default 1,000,000-byte line limit.
IMAP_UID_SEARCH_SPAN = 2000
IMAP_UID_SEARCH_SPAN_MAX = 20000


def imap_quote(value: str) -> str:
    """Quote an IMAP string and escape backslash and double-quote.

    Control characters, including CR and LF, are rejected so a search string
    cannot break out of the quoted atom.
    """
    text = value or ""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise ValueError("IMAP search text cannot contain control characters.")
    escaped = text.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def imap_from_search(sender_email: str) -> str:
    """IMAP ``UID SEARCH`` criteria for one sender address.

    IMAP ``FROM`` is a substring match over the whole header, so callers must
    still verify the parsed address before deleting.
    """
    return f"FROM {imap_quote((sender_email or '').strip())}"


def imap_xgm_raw_from_search(query: str) -> str:
    """Gmail ``UID SEARCH X-GM-RAW`` criteria for a ``from:`` query.

    Gmail's search can match a display name or address more loosely than
    IMAP ``FROM``. Callers still fetch headers and keep only matching From
    lines. Control characters are rejected by ``imap_quote``.
    """
    text = (query or "").strip()
    return f"X-GM-RAW {imap_quote('from:' + text)}"


def chunk_ids(msg_ids: Sequence[str] | Iterable[str], size: int) -> Iterator[list[str]]:
    """Yield stable, de-duplicated ID batches of at most ``size`` items."""
    unique = list(dict.fromkeys(str(item) for item in msg_ids))
    batch_size = max(1, int(size))
    for start in range(0, len(unique), batch_size):
        yield unique[start : start + batch_size]
