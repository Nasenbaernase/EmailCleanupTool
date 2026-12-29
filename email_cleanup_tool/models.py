"""Shared data models for messages, senders, paging, and deletion.

The GUI, controller, cache, and backends all speak these dataclasses so a
Demo mailbox, IMAP session, or Gmail Google sign-in backend can be swapped without
changing the rest of the app.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Optional


class FolderId(str, Enum):
    """Mailbox the user is cleaning. Inbox is the default; Spam stays selectable."""

    SPAM = "SPAM"
    INBOX = "INBOX"

    @property
    def label(self) -> str:
        return "Spam" if self is FolderId.SPAM else "Inbox"


class DeleteMode(str, Enum):
    TRASH = "trash"
    PERMANENT = "permanent"

    @property
    def label(self) -> str:
        if self is DeleteMode.TRASH:
            return "Move to Trash"
        return "Permanently Delete (irreversible)"


class DeleteScope(str, Enum):
    LOADED = "loaded"
    ALL_IN_FOLDER = "all_in_folder"


class SortKey(str, Enum):
    COUNT_DESC = "count_desc"
    SIZE_DESC = "size_desc"
    DATE_DESC = "date_desc"
    SENDER_ASC = "sender_asc"


PAGE_SIZE_CHOICES = (250, 500, 1000, 2000)
DEFAULT_PAGE_SIZE = 1000
MESSAGE_LIST_LIMIT = 2000


@dataclass
class SpamMessage:
    """Lightweight header record. Body/snippet are loaded lazily.

    ``size_bytes`` comes from Gmail ``sizeEstimate``, IMAP ``RFC822.SIZE``, or
    the demo dataset. Exact bytes stay in SQLite; the UI formats MB/KB.
    """

    msg_id: str
    sender_email: str
    display_name: str
    subject: str
    date: Optional[datetime]
    date_raw: str = ""
    from_raw: str = ""
    snippet: str = ""
    body: str = ""
    body_loaded: bool = False
    size_bytes: int = 0

    @property
    def timestamp(self) -> float:
        if self.date is None:
            return 0.0
        try:
            return self.date.timestamp()
        except (OSError, OverflowError, ValueError):
            return 0.0

    @property
    def date_iso(self) -> str:
        if self.date is None:
            return ""
        return self.date.isoformat()


@dataclass
class SenderGroup:
    """One normalized sender plus aggregated count and total ``size_bytes``."""

    email: str
    display_name: str
    display_names: list[str] = field(default_factory=list)
    count: int = 0
    latest_date: Optional[datetime] = None
    latest_timestamp: float = 0.0
    size_bytes: int = 0


@dataclass
class PageCursor:
    """Opaque resume token: Gmail pageToken, IMAP oldest UID, or demo offset."""

    token: Optional[str] = None
    oldest_uid: Optional[str] = None
    newest_uid: Optional[str] = None
    offset: int = 0
    complete: bool = False

    def to_storage(self) -> str:
        parts = [
            self.token or "",
            self.oldest_uid or "",
            self.newest_uid or "",
            str(self.offset),
            "1" if self.complete else "0",
        ]
        return "|".join(parts)

    @classmethod
    def from_storage(cls, raw: Optional[str]) -> "PageCursor":
        if not raw:
            return cls()
        parts = raw.split("|")
        while len(parts) < 5:
            parts.append("")
        token, oldest, newest, offset, complete = parts[:5]
        try:
            offset_i = int(offset or 0)
        except ValueError:
            offset_i = 0
        return cls(
            token=token or None,
            oldest_uid=oldest or None,
            newest_uid=newest or None,
            offset=offset_i,
            complete=complete == "1",
        )


@dataclass
class PageResult:
    messages: list[SpamMessage]
    cursor: PageCursor
    estimated_total: Optional[int] = None
    fetched_count: int = 0


@dataclass
class IdPage:
    ids: list[str]
    cursor: PageCursor
    estimated_total: Optional[int] = None


@dataclass
class ResolvedDelete:
    """Message ids plus the folder context they were resolved in."""

    ids: list[str]
    folder: FolderId
    account_key: str
    uidvalidity: str = ""
    backend: object = None


@dataclass
class DeleteResult:
    requested: int = 0
    deleted: int = 0
    errors: list[str] = field(default_factory=list)
    deleted_ids: list[str] = field(default_factory=list)
    moved_ids: list[str] = field(default_factory=list)
    freed_bytes: int = 0

    @property
    def ok(self) -> bool:
        return not self.errors and self.deleted == self.requested


@dataclass
class SyncState:
    account_key: str
    folder: str
    cursor: PageCursor
    total_indexed: int = 0
    estimated_total: Optional[int] = None
    last_sync_time: str = ""
    complete: bool = False
    uidvalidity: str = ""


@dataclass
class ConnectionStatus:
    connected: bool = False
    backend_name: str = ""
    account_label: str = ""
    detail: str = "Not connected"
