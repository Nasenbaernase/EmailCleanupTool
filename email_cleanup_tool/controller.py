"""Business logic: cache-backed paging, grouping, lazy bodies, and deletion."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional, Sequence

from .backends.base import SpamBackend
from .cache import HeaderCache
from .grouping import filter_messages, filter_senders, sort_messages, sort_senders
from .headers import format_size_mb
from .models import (
    DEFAULT_PAGE_SIZE,
    MESSAGE_LIST_LIMIT,
    DeleteMode,
    DeleteResult,
    DeleteScope,
    FolderId,
    PageCursor,
    SenderGroup,
    SortKey,
    SpamMessage,
)
from .paths import default_cache_path

ProgressFn = Callable[[str, int, Optional[int]], None]
CancelFn = Callable[[], bool]


class SpamCleanerController:
    """Coordinates backends, the SQLite cache, filtering, and deletion.

    The GUI never talks to IMAP directly. It asks the
    controller to connect, page headers into the cache, and delete either
    the indexed IDs or every server-side match for a sender.
    """

    def __init__(self, cache_path: Optional[Path | str] = None) -> None:
        self.cache = HeaderCache(cache_path or default_cache_path())
        self.backend: Optional[SpamBackend] = None
        self.folder: FolderId = FolderId.INBOX
        self.page_size: int = DEFAULT_PAGE_SIZE
        self.query: str = ""
        self.sort_key: SortKey = SortKey.COUNT_DESC
        self.message_sort_column: str = "date"
        self.message_sort_desc: bool = True

    def close(self) -> None:
        if self.backend is not None:
            try:
                self.backend.disconnect()
            except Exception:
                pass
            self.backend = None
        self.cache.close()

    @property
    def account_key(self) -> str:
        if self.backend is None:
            return ""
        return self.backend.account_key()

    def connect(self, backend: SpamBackend) -> None:
        if self.backend is not None:
            try:
                self.backend.disconnect()
            except Exception:
                pass
        backend.connect()
        self.backend = backend

    def disconnect(self) -> None:
        if self.backend is not None:
            self.backend.disconnect()
            self.backend = None

    def _require_backend(self) -> SpamBackend:
        if self.backend is None or not self.backend.is_connected():
            raise RuntimeError("Connect to a mailbox first.")
        return self.backend

    def cached_sender_groups(self) -> list[SenderGroup]:
        if not self.account_key:
            return []
        groups = self.cache.list_senders(self.account_key, self.folder.value)
        subjects: dict[str, list[str]] = {}
        if (self.query or "").strip():
            # Subject text is only needed when the Quick Filter is active.
            subjects = self.cache.subjects_by_sender(self.account_key, self.folder.value)
        filtered = filter_senders(groups, self.query, subjects)
        return sort_senders(filtered, self.sort_key)

    def cached_messages(
        self,
        sender_emails: Optional[Sequence[str]] = None,
        limit: int = MESSAGE_LIST_LIMIT,
    ) -> list[SpamMessage]:
        if not self.account_key:
            return []
        query = (self.query or "").strip()
        if query:
            # Filtering is a substring match across sender, name, and subject,
            # so the matching rows still have to be scanned in Python.
            messages = self.cache.list_messages(
                self.account_key,
                self.folder.value,
                sender_emails=sender_emails,
                limit=None,
            )
            messages = filter_messages(messages, query)
            messages = sort_messages(
                messages, self.message_sort_column, self.message_sort_desc
            )
            if limit is not None:
                return messages[:limit]
            return messages
        # The message pane only shows ``MESSAGE_LIST_LIMIT`` rows. Ask SQLite
        # for that window instead of loading every header in a huge folder.
        return self.cache.list_messages(
            self.account_key,
            self.folder.value,
            sender_emails=sender_emails,
            limit=limit,
            order_column=self.message_sort_column,
            descending=self.message_sort_desc,
        )

    def indexed_count(self) -> int:
        if not self.account_key:
            return 0
        return self.cache.count_messages(self.account_key, self.folder.value)

    def indexed_sender_count(self) -> int:
        if not self.account_key:
            return 0
        return self.cache.count_senders(self.account_key, self.folder.value)

    def indexed_size_bytes(self) -> int:
        if not self.account_key:
            return 0
        return self.cache.total_size_bytes(self.account_key, self.folder.value)

    def sync_state(self):
        if not self.account_key:
            return None
        return self.cache.get_sync_state(self.account_key, self.folder.value)

    def load_page(
        self,
        *,
        resume: bool = True,
        refresh_new: bool = False,
        progress: Optional[ProgressFn] = None,
        cancelled: Optional[CancelFn] = None,
        on_saved: Optional[Callable[[], None]] = None,
    ) -> int:
        backend = self._require_backend()
        state = self.cache.get_sync_state(self.account_key, self.folder.value)
        newer_than = None
        cursor: Optional[PageCursor] = None
        if refresh_new:
            newer_than = state.cursor.newest_uid
            cursor = state.cursor
        elif resume:
            cursor = state.cursor
            if cursor.complete:
                return 0
        known = self.cache.known_ids(self.account_key, self.folder.value)
        saved_ids: set[str] = set()

        def _persist(messages) -> None:
            fresh = [item for item in messages if item.msg_id not in saved_ids]
            if not fresh:
                return
            self.cache.upsert_messages(self.account_key, self.folder.value, fresh)
            saved_ids.update(item.msg_id for item in fresh)
            # Keep the folder incomplete until the page window is fully processed.
            partial = PageCursor(
                token=cursor.token if cursor else None,
                oldest_uid=cursor.oldest_uid if cursor else None,
                newest_uid=cursor.newest_uid if cursor else None,
                offset=cursor.offset if cursor else 0,
                complete=False,
            )
            if not refresh_new:
                digit_ids = [item.msg_id for item in fresh if str(item.msg_id).isdigit()]
                if digit_ids:
                    oldest_fresh = str(min(int(item) for item in digit_ids))
                    if partial.oldest_uid and str(partial.oldest_uid).isdigit():
                        partial.oldest_uid = str(min(int(partial.oldest_uid), int(oldest_fresh)))
                    else:
                        partial.oldest_uid = oldest_fresh
                if fresh and not partial.newest_uid:
                    partial.newest_uid = fresh[0].msg_id
            self.cache.save_sync_state(
                self.account_key,
                self.folder.value,
                partial,
                estimated_total=state.estimated_total,
                complete=False,
            )
            if on_saved:
                on_saved()

        result = backend.fetch_page(
            self.folder,
            self.page_size,
            cursor=cursor,
            progress=progress,
            cancelled=cancelled,
            newer_than_uid=newer_than,
            skip_ids=known,
            on_messages=_persist,
        )
        leftover = [item for item in result.messages if item.msg_id not in saved_ids]
        if leftover:
            self.cache.upsert_messages(self.account_key, self.folder.value, leftover)
            saved_ids.update(item.msg_id for item in leftover)
        merged = result.cursor
        if refresh_new:
            # Keep the older-mail cursor so Load More / Pre-load can resume.
            merged = PageCursor(
                token=state.cursor.token,
                oldest_uid=state.cursor.oldest_uid,
                newest_uid=result.cursor.newest_uid or state.cursor.newest_uid,
                offset=state.cursor.offset,
                complete=state.cursor.complete,
            )
        elif resume and state.cursor.newest_uid and not merged.newest_uid:
            merged.newest_uid = state.cursor.newest_uid
        elif not resume and not refresh_new:
            pass
        if not refresh_new and state.cursor.newest_uid and not merged.newest_uid:
            merged.newest_uid = state.cursor.newest_uid
        if result.messages and not merged.newest_uid:
            merged.newest_uid = result.messages[0].msg_id
        if refresh_new and result.messages:
            merged.newest_uid = result.messages[0].msg_id
        self.cache.save_sync_state(
            self.account_key,
            self.folder.value,
            merged,
            estimated_total=result.estimated_total,
            complete=merged.complete,
        )
        if on_saved and saved_ids:
            on_saved()
        return len(saved_ids) if saved_ids else len(result.messages)

    def preload_until_complete(
        self,
        progress: Optional[ProgressFn] = None,
        cancelled: Optional[CancelFn] = None,
        max_pages: Optional[int] = None,
        on_saved: Optional[Callable[[], None]] = None,
    ) -> int:
        total_loaded = 0
        pages = 0
        while True:
            if cancelled and cancelled():
                break
            state = self.sync_state()
            if state and state.complete:
                break
            before = (
                state.cursor.oldest_uid if state else None,
                state.cursor.offset if state else 0,
                state.cursor.token if state else None,
                bool(state and state.complete),
                self.indexed_count(),
            )
            loaded = self.load_page(
                resume=True,
                progress=progress,
                cancelled=cancelled,
                on_saved=on_saved,
            )
            total_loaded += loaded
            pages += 1
            after_state = self.sync_state()
            after = (
                after_state.cursor.oldest_uid if after_state else None,
                after_state.cursor.offset if after_state else 0,
                after_state.cursor.token if after_state else None,
                bool(after_state and after_state.complete),
                self.indexed_count(),
            )
            if loaded == 0 and after == before:
                break
            if max_pages is not None and pages >= max_pages:
                break
        return total_loaded

    def get_message_body(self, msg_id: str) -> str:
        backend = self._require_backend()
        return backend.get_message_body(self.folder, msg_id)

    def loaded_ids_for_senders(self, sender_emails: Sequence[str]) -> list[str]:
        if not self.account_key:
            return []
        return self.cache.message_ids_for_senders(
            self.account_key, self.folder.value, sender_emails
        )

    def size_for_ids(self, msg_ids: Sequence[str]) -> int:
        if not self.account_key:
            return 0
        return self.cache.total_size_bytes(
            self.account_key, self.folder.value, msg_ids=msg_ids
        )

    def size_for_senders(self, sender_emails: Sequence[str]) -> int:
        if not self.account_key:
            return 0
        return self.cache.total_size_bytes(
            self.account_key, self.folder.value, sender_emails=sender_emails
        )

    def resolve_delete_ids(
        self,
        sender_emails: Sequence[str],
        scope: DeleteScope,
        progress: Optional[ProgressFn] = None,
        cancelled: Optional[CancelFn] = None,
    ) -> list[str]:
        if scope is DeleteScope.LOADED:
            return self.loaded_ids_for_senders(sender_emails)
        backend = self._require_backend()
        ids: list[str] = []
        for email in sender_emails:
            found = backend.search_all_sender_ids(
                self.folder, email, cancelled=cancelled, progress=progress
            )
            ids.extend(found)
        return list(dict.fromkeys(ids))

    def delete_messages(
        self,
        msg_ids: Sequence[str],
        mode: DeleteMode,
        progress: Optional[ProgressFn] = None,
        cancelled: Optional[CancelFn] = None,
    ) -> DeleteResult:
        backend = self._require_backend()
        freed = self.size_for_ids(msg_ids)
        result = backend.delete_ids(
            self.folder, msg_ids, mode, progress=progress, cancelled=cancelled
        )
        if result.deleted_ids:
            self.cache.delete_messages(self.account_key, self.folder.value, result.deleted_ids)
        if not result.freed_bytes:
            result.freed_bytes = freed if result.deleted else 0
        return result

    def status_summary(self, selected_senders: int = 0, selected_messages: int = 0) -> str:
        backend_name = self.backend.name if self.backend else "Not connected"
        account = self.backend.account_label() if self.backend else ""
        state = self.sync_state()
        indexed = self.indexed_count()
        senders = self.indexed_sender_count()
        size = format_size_mb(self.indexed_size_bytes())
        estimate = ""
        if state and state.estimated_total:
            estimate = f" / ~{state.estimated_total} in folder"
        complete = "index complete" if state and state.complete else "index partial"
        selection = ""
        if selected_senders:
            selection = f"  |  Selected {selected_senders} sender(s), {selected_messages} message(s)"
        account_bit = f" ({account})" if account else ""
        return (
            f"{backend_name}{account_bit}  |  {self.folder.label}  |  "
            f"{indexed} indexed{estimate}  |  {senders} senders  |  {size}  |  {complete}"
            f"{selection}"
        )
