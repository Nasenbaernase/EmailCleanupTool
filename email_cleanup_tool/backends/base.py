"""Abstract backend interface shared by Demo, IMAP, and Gmail Google sign-in."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Callable, Optional, Sequence

from ..models import DeleteMode, FolderId, IdPage, PageCursor, PageResult, SpamMessage

ProgressCallback = Callable[[str, int, Optional[int]], None]
CancelCallback = Callable[[], bool]


class BackendError(Exception):
    """User-facing backend failure. Never include passwords or tokens."""

    def __init__(self, message: str = "", moved_ids: Optional[Sequence[str]] = None) -> None:
        super().__init__(message)
        self.moved_ids = [str(item) for item in (moved_ids or [])]


class MissingOAuthDependencies(BackendError):
    """Raised when optional Google API packages are not installed."""


OAUTH_INSTALL_HINT = (
    "Gmail (Google sign-in) needs optional packages that are not installed.\n\n"
    "Demo Mode and IMAP (Any Email Host) work with zero third-party packages.\n\n"
    "To enable Google sign-in, run:\n"
    "    pip install -r requirements-oauth.txt\n\n"
    "Then follow docs/GMAIL_OAUTH_SETUP.md to create a Desktop credentials.json file."
)


def oauth_packages_available() -> bool:
    try:
        import google.auth  # noqa: F401
        import google_auth_oauthlib  # noqa: F401
        return True
    except ImportError:
        return False


class SpamBackend(ABC):
    """All GUI and business logic talks to this interface.

    Listing is always header-only and paginated. Bodies are fetched later
    with ``get_message_body``. Sender wipes use ``search_sender_ids`` so a
    huge mailbox does not have to be fully downloaded first.
    """

    name: str = "backend"

    @abstractmethod
    def connect(self) -> None:
        raise NotImplementedError

    @abstractmethod
    def disconnect(self) -> None:
        raise NotImplementedError

    @abstractmethod
    def is_connected(self) -> bool:
        raise NotImplementedError

    @abstractmethod
    def account_key(self) -> str:
        raise NotImplementedError

    @abstractmethod
    def account_label(self) -> str:
        raise NotImplementedError

    @abstractmethod
    def fetch_page(
        self,
        folder: FolderId,
        page_size: int,
        cursor: Optional[PageCursor] = None,
        progress: Optional[ProgressCallback] = None,
        cancelled: Optional[CancelCallback] = None,
        newer_than_uid: Optional[str] = None,
        skip_ids: Optional[set[str]] = None,
        on_messages: Optional[Callable[[Sequence[SpamMessage]], None]] = None,
    ) -> PageResult:
        """Fetch one page of header-only metadata, newest first.

        ``skip_ids`` are already cached and must not be downloaded again.
        ``on_messages`` is invoked as each chunk arrives so the controller
        can persist progress before the page finishes.
        """
        raise NotImplementedError

    @abstractmethod
    def get_message_body(self, folder: FolderId, msg_id: str) -> str:
        """Lazy-load a plain-text body/snippet for the reading pane."""
        raise NotImplementedError

    @abstractmethod
    def search_sender_ids(
        self,
        folder: FolderId,
        sender_email: str,
        page_size: int = 500,
        cursor: Optional[PageCursor] = None,
        cancelled: Optional[CancelCallback] = None,
    ) -> IdPage:
        """Server-side search for every message id from one sender in a folder."""
        raise NotImplementedError

    @abstractmethod
    def delete_ids(
        self,
        folder: FolderId,
        msg_ids: Sequence[str],
        mode: DeleteMode,
        progress: Optional[ProgressCallback] = None,
        cancelled: Optional[CancelCallback] = None,
        expected_uidvalidity: str = "",
    ) -> "DeleteResult":
        raise NotImplementedError

    def search_from_query(
        self,
        folder: FolderId,
        query: str,
        progress: Optional[ProgressCallback] = None,
        cancelled: Optional[CancelCallback] = None,
        on_messages: Optional[Callable[[Sequence[SpamMessage]], None]] = None,
        skip_ids: Optional[set[str]] = None,
    ) -> list[SpamMessage]:
        """Search the server for messages whose From matches ``query``.

        ``query`` may be an address or a display name. Matching headers are
        returned so the controller can cache them without paging the folder.
        """
        raise NotImplementedError("This backend cannot search the server by sender.")

    def search_all_sender_ids(
        self,
        folder: FolderId,
        sender_email: str,
        cancelled: Optional[CancelCallback] = None,
        progress: Optional[ProgressCallback] = None,
    ) -> list[str]:
        ids: list[str] = []
        cursor: Optional[PageCursor] = None
        while True:
            if cancelled and cancelled():
                break
            page = self.search_sender_ids(
                folder, sender_email, page_size=500, cursor=cursor, cancelled=cancelled
            )
            ids.extend(page.ids)
            if progress:
                progress(f"Found {len(ids)} messages from {sender_email}", len(ids), page.estimated_total)
            if page.cursor.complete or not page.ids:
                break
            cursor = page.cursor
        # Preserve order, drop duplicates.
        seen: set[str] = set()
        unique: list[str] = []
        for msg_id in ids:
            if msg_id not in seen:
                seen.add(msg_id)
                unique.append(msg_id)
        return unique


# Imported at the bottom to avoid a circular import in type checkers.
from ..models import DeleteResult  # noqa: E402
