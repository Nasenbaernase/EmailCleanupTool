"""Business logic: cache-backed paging, grouping, lazy bodies, and deletion."""

from __future__ import annotations

import bisect
import threading
import time
from pathlib import Path
from typing import Callable, Optional, Sequence

from .backends.base import SpamBackend
from .cache import HeaderCache
from .grouping import sort_senders
from .headers import format_size_mb, is_untrustworthy_address
from .models import (
    DEFAULT_PAGE_SIZE,
    MESSAGE_LIST_LIMIT,
    DeleteMode,
    DeleteResult,
    DeleteScope,
    FolderId,
    PageCursor,
    ResolvedDelete,
    SenderGroup,
    SortKey,
    SpamMessage,
)
from .paths import default_cache_path

ProgressFn = Callable[[str, int, Optional[int]], None]
CancelFn = Callable[[], bool]


def _fold_text(value: Optional[str]) -> str:
    return " ".join((value or "").split()).casefold()


def _sender_is_stale_parse(sender: Optional[str]) -> bool:
    from .headers import UNKNOWN_SENDER, is_valid_mailbox

    text = sender or ""
    return (not text) or text == UNKNOWN_SENDER or "\ufffd" in text or not is_valid_mailbox(text)


def _headers_agree(local: SpamMessage, remote: SpamMessage) -> bool:
    """Compare cached and server headers, tolerating formatting differences.

    Size and date are the immutable checks. Subject and sender may differ by
    unfolding, whitespace, or decoding, but a real sender or size change is a
    mismatch.
    """
    if int(local.size_bytes or 0) != int(remote.size_bytes or 0):
        return False
    if local.date and remote.date and abs(local.timestamp - remote.timestamp) > 1:
        return False
    if _fold_text(local.sender_email) != _fold_text(remote.sender_email):
        # Size and date already match. An old garbled or invalid cached sender
        # is a parser difference, not proof that the folder was renumbered.
        if _sender_is_stale_parse(local.sender_email):
            return True
        return False
    local_subject = _fold_text(local.subject)
    remote_subject = _fold_text(remote.subject)
    if local_subject != remote_subject:
        # Same size, date, and sender: a subject formatting difference is not
        # enough to wipe the folder cache.
        if local_subject.replace(" ", "") != remote_subject.replace(" ", ""):
            return False
    return True


def _spread_sample(ids: Sequence[str], count: int) -> list[str]:
    """Pick samples across the full UID range, not only the lowest UIDs."""
    if len(ids) <= count:
        return list(ids)
    if count <= 1:
        return [ids[0]]
    last = len(ids) - 1
    picked: list[str] = []
    seen: set[str] = set()
    for index in range(count):
        item = ids[round(index * last / (count - 1))]
        if item not in seen:
            picked.append(item)
            seen.add(item)
    return picked


class SpamCleanerController:
    """Coordinates backends, the SQLite cache, filtering, and deletion.

    The GUI never talks to IMAP directly. It asks the
    controller to connect, page headers into the cache, and delete either
    the indexed IDs or every server-side match for a sender.
    """

    def __init__(self, cache_path: Optional[Path | str] = None) -> None:
        self.cache = HeaderCache(cache_path or default_cache_path())
        self.backend: Optional[SpamBackend] = None
        self.offline_account_key: str = ""
        self.offline_account_label: str = ""
        self.folder: FolderId = FolderId.INBOX
        self.page_size: int = DEFAULT_PAGE_SIZE
        self.query: str = ""
        self.sort_key: SortKey = SortKey.COUNT_DESC
        self.message_sort_column: str = "date"
        self.message_sort_desc: bool = True
        self.message_keyword: str = ""
        self._sender_groups_cache: Optional[tuple[tuple[str, str, int], list[SenderGroup]]] = None
        self._sender_groups_lock = threading.Lock()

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
        if self.backend is not None:
            return self.backend.account_key()
        return self.offline_account_key or ""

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

    def _all_sender_groups(self, folder: Optional[FolderId] = None) -> list[SenderGroup]:
        folder_id = folder or self.folder
        token = (self.account_key, folder_id.value, self.cache.generation)
        with self._sender_groups_lock:
            cached = self._sender_groups_cache
            if cached is not None and cached[0] == token:
                return cached[1]
        gen_before = self.cache.generation
        groups = self.cache.list_senders(self.account_key, folder_id.value)
        gen_after = self.cache.generation
        token = (self.account_key, folder_id.value, gen_after)
        if gen_before == gen_after:
            with self._sender_groups_lock:
                self._sender_groups_cache = (token, groups)
        return groups

    def cached_sender_groups(
        self,
        query: Optional[str] = None,
        sort_key: Optional[SortKey] = None,
        folder: Optional[FolderId] = None,
    ) -> list[SenderGroup]:
        if not self.account_key:
            return []
        folder_id = folder or self.folder
        groups = self._all_sender_groups(folder_id)
        query_text = (self.query if query is None else query) or ""
        query_text = query_text.strip()
        if query_text:
            matching = self.cache.sender_emails_matching_query(
                self.account_key, folder_id.value, query_text
            )
            groups = [group for group in groups if group.email in matching]
        return sort_senders(groups, self.sort_key if sort_key is None else sort_key)

    def cached_messages(
        self,
        sender_emails: Optional[Sequence[str]] = None,
        limit: int = MESSAGE_LIST_LIMIT,
        query: Optional[str] = None,
        folder: Optional[FolderId] = None,
        order_column: Optional[str] = None,
        descending: Optional[bool] = None,
        keyword: Optional[str] = None,
    ) -> list[SpamMessage]:
        if not self.account_key:
            return []
        folder_id = folder or self.folder
        query_text = (self.query if query is None else query) or ""
        keyword_text = (self.message_keyword if keyword is None else keyword) or ""
        # SQLite applies the Quick Filter, sort, and 2,000-row window so a
        # 500,000-message folder is never materialized in Python just to
        # paint the message pane.
        return self.cache.list_messages(
            self.account_key,
            folder_id.value,
            sender_emails=sender_emails,
            limit=limit,
            order_column=self.message_sort_column if order_column is None else order_column,
            descending=self.message_sort_desc if descending is None else descending,
            query=query_text.strip(),
            keyword=keyword_text.strip(),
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

    def _operation_context(
        self,
        folder: Optional[FolderId] = None,
        backend: Optional[SpamBackend] = None,
    ) -> tuple[SpamBackend, str, FolderId]:
        """Capture backend, account, and folder for one operation."""
        active = backend or self._require_backend()
        chosen = self.folder if folder is None else folder
        return active, active.account_key(), chosen

    def _backend_uidvalidity(self, backend: SpamBackend, folder: FolderId) -> str:
        reader = getattr(backend, "folder_uidvalidity", None)
        if not callable(reader):
            return ""
        return str(reader(folder) or "")

    def _sync_uidvalidity(self, backend: SpamBackend, folder: FolderId, account_key: str) -> None:
        live = self._backend_uidvalidity(backend, folder)
        if not live:
            return
        state = self.cache.get_sync_state(account_key, folder.value)
        cached_count = self.cache.count_messages(account_key, folder.value)
        if state.uidvalidity and state.uidvalidity != live:
            self.cache.reset_folder(account_key, folder.value)
            self.cache.set_uidvalidity(account_key, folder.value, live)
            return
        if not state.uidvalidity and cached_count:
            if not self._sample_cached_headers_match(backend, folder, account_key):
                self.cache.reset_folder(account_key, folder.value)
        self.cache.set_uidvalidity(account_key, folder.value, live)

    def _sample_cached_headers_match(
        self, backend: SpamBackend, folder: FolderId, account_key: str
    ) -> bool:
        fetcher = getattr(backend, "fetch_headers_for_uids", None)
        if not callable(fetcher):
            raise RuntimeError(
                "This folder cache has no UIDVALIDITY, and the server headers "
                "could not be checked. Refresh was stopped so the cache was not wiped."
            )
        ids = sorted(
            (item for item in self.cache.known_ids(account_key, folder.value) if str(item).isdigit()),
            key=lambda item: int(item),
        )
        if not ids:
            return True
        sample = _spread_sample(ids, 20)
        try:
            fetched = fetcher(folder, sample)
        except Exception as exc:
            raise RuntimeError(
                "Could not verify the existing cache against the server. "
                "The local cache was left unchanged."
            ) from exc
        by_id = {item.msg_id: item for item in fetched}
        cached = self.cache.messages_by_ids(account_key, folder.value, sample)
        matched = 0
        missing = 0
        for msg_id in sample:
            local = cached.get(msg_id)
            remote = by_id.get(msg_id)
            if remote is None:
                missing += 1
                continue
            if local is None:
                return False
            if not _headers_agree(local, remote):
                return False
            matched += 1
        if matched == 0:
            return False
        # A few messages deleted elsewhere can be reconciled later. Reset only
        # when too little of the sample can still be verified.
        return missing <= max(1, len(sample) // 4)

    def _require_matching_uidvalidity(
        self, backend: SpamBackend, folder: FolderId, account_key: str
    ) -> None:
        live = self._backend_uidvalidity(backend, folder)
        stored = self.cache.get_sync_state(account_key, folder.value).uidvalidity
        if not live or not stored or live != stored:
            raise RuntimeError(
                "The folder's UIDVALIDITY changed or could not be verified. "
                "Refresh the folder before deleting so stale message ids are not used."
            )

    def _migrate_newest_uid(self, folder: FolderId, account_key: str) -> None:
        """One-time repair for caches whose newest_uid regressed on an older build."""
        state = self.cache.get_sync_state(account_key, folder.value)
        if self.cache.newest_uid_migrated(account_key, folder.value):
            return
        highest = self.cache.max_cached_uid(account_key, folder.value)
        if highest is None:
            self.cache.mark_newest_uid_migrated(account_key, folder.value)
            return
        current = state.cursor.newest_uid
        try:
            current_n = int(current) if current and str(current).isdigit() else 0
        except ValueError:
            current_n = 0
        if current_n >= highest:
            self.cache.mark_newest_uid_migrated(account_key, folder.value)
            return
        repaired = PageCursor(
            token=state.cursor.token,
            oldest_uid=state.cursor.oldest_uid,
            newest_uid=str(highest),
            offset=state.cursor.offset,
            complete=state.cursor.complete,
        )
        self.cache.save_sync_state(
            account_key,
            folder.value,
            repaired,
            estimated_total=state.estimated_total,
            complete=state.complete,
        )
        self.cache.mark_newest_uid_migrated(account_key, folder.value)

    def reconcile_missing_messages(
        self,
        limit: int = 20000,
        cancelled: Optional[CancelFn] = None,
        time_budget_s: float = 1.0,
        progress: Optional[ProgressFn] = None,
    ) -> int:
        """Remove cached ids the server confirms are gone.

        Bounded UID SEARCH windows walk the folder, with a short time budget.
        Errors, unreadable replies, and cancellation prune nothing and do not
        fail the surrounding refresh.
        """
        if self.backend is None:
            return 0
        backend, account_key, folder = self._operation_context()
        searcher = getattr(backend, "search_uids_in_range", None)
        if not callable(searcher) or not account_key:
            return 0
        if cancelled and cancelled():
            return 0
        try:
            self._sync_uidvalidity(backend, folder, account_key)
        except Exception:
            if progress:
                progress("Could not check for messages deleted elsewhere.", 0, None)
            return 0
        uids = sorted(
            int(item)
            for item in self.cache.known_ids(account_key, folder.value)
            if str(item).isdigit()
        )
        if not uids:
            return 0
        deadline = time.monotonic() + max(0.0, float(time_budget_s))
        removed = 0
        checked = 0
        window_size = max(1, int(limit))
        start_after = self.cache.reconcile_after_uid(account_key, folder.value)
        wrapped = False
        while uids and time.monotonic() < deadline:
            if cancelled and cancelled():
                return removed
            after = self.cache.reconcile_after_uid(account_key, folder.value)
            start = bisect.bisect_right(uids, after)
            window = uids[start : start + window_size]
            if not window:
                if wrapped or after == 0:
                    break
                self.cache.set_reconcile_after_uid(account_key, folder.value, 0)
                wrapped = True
                continue
            low, high = window[0], window[-1]
            try:
                found = searcher(folder, low, high)
            except Exception:
                if progress:
                    progress("Could not check for messages deleted elsewhere.", 0, None)
                return removed
            if cancelled and cancelled():
                return removed
            found_ids = set(found)
            missing = [uid for uid in window if uid not in found_ids]
            if missing:
                missing_ids = [str(uid) for uid in missing]
                removed += self.cache.delete_messages(
                    account_key, folder.value, missing_ids
                )
                missing_set = set(missing)
                uids = [uid for uid in uids if uid not in missing_set]
            self.cache.set_reconcile_after_uid(account_key, folder.value, high)
            checked += len(window)
            if progress:
                progress(
                    f"Checked {checked} cached messages for deletions elsewhere...",
                    checked,
                    len(uids),
                )
            if not uids:
                break
            if wrapped and high >= start_after:
                break
            if not wrapped and high >= uids[-1]:
                break
        return removed

    def selected_message_count(
        self,
        sender_emails: Optional[Sequence[str]] = None,
        query: Optional[str] = None,
        keyword: Optional[str] = None,
    ) -> int:
        if not self.account_key:
            return 0
        query_text = (self.query if query is None else query) or ""
        keyword_text = (self.message_keyword if keyword is None else keyword) or ""
        return self.cache.count_matching_messages(
            self.account_key,
            self.folder.value,
            sender_emails=sender_emails or None,
            query=query_text.strip(),
            keyword=keyword_text.strip(),
        )

    def load_page(
        self,
        *,
        resume: bool = True,
        refresh_new: bool = False,
        progress: Optional[ProgressFn] = None,
        cancelled: Optional[CancelFn] = None,
        on_saved: Optional[Callable[[], None]] = None,
        folder: Optional[FolderId] = None,
        backend: Optional[SpamBackend] = None,
    ) -> int:
        backend, account_key, folder = self._operation_context(folder, backend)
        self._sync_uidvalidity(backend, folder, account_key)
        self._migrate_newest_uid(folder, account_key)
        state = self.cache.get_sync_state(account_key, folder.value)
        newer_than = None
        cursor: Optional[PageCursor] = None
        if refresh_new and not state.cursor.oldest_uid:
            # A UIDVALIDITY reset emptied the folder cache. Load it as a fresh page.
            refresh_new = False
            resume = False
        if refresh_new:
            newer_than = state.cursor.newest_uid
            cursor = state.cursor
        elif resume:
            cursor = state.cursor
            if cursor.complete:
                return 0
        known = self.cache.known_ids(account_key, folder.value)
        saved_ids: set[str] = set()

        def _persist(messages) -> None:
            fresh = [item for item in messages if item.msg_id not in saved_ids]
            if not fresh:
                return
            self.cache.upsert_messages(account_key, folder.value, fresh)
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
                account_key,
                folder.value,
                partial,
                estimated_total=state.estimated_total,
                complete=False,
            )
            if on_saved:
                on_saved()

        result = backend.fetch_page(
            folder,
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
            self.cache.upsert_messages(account_key, folder.value, leftover)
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
        if refresh_new and result.cursor.newest_uid:
            merged.newest_uid = result.cursor.newest_uid
        if state.cursor.newest_uid and merged.newest_uid:
            try:
                merged.newest_uid = str(max(int(state.cursor.newest_uid), int(merged.newest_uid)))
            except ValueError:
                pass
        self.cache.save_sync_state(
            account_key,
            folder.value,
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
        backend, account_key, folder = self._operation_context()
        total_loaded = 0
        pages = 0
        while True:
            if cancelled and cancelled():
                break
            state = self.cache.get_sync_state(account_key, folder.value)
            if state and state.complete:
                break
            before = (
                state.cursor.oldest_uid if state else None,
                state.cursor.offset if state else 0,
                state.cursor.token if state else None,
                bool(state and state.complete),
                self.cache.count_messages(account_key, folder.value),
            )
            loaded = self.load_page(
                resume=True,
                progress=progress,
                cancelled=cancelled,
                on_saved=on_saved,
                folder=folder,
                backend=backend,
            )
            total_loaded += loaded
            pages += 1
            after_state = self.cache.get_sync_state(account_key, folder.value)
            after = (
                after_state.cursor.oldest_uid if after_state else None,
                after_state.cursor.offset if after_state else 0,
                after_state.cursor.token if after_state else None,
                bool(after_state and after_state.complete),
                self.cache.count_messages(account_key, folder.value),
            )
            if loaded == 0 and after == before:
                break
            if max_pages is not None and pages >= max_pages:
                break
        return total_loaded

    def search_sender_on_server(
        self,
        query: str,
        progress: Optional[ProgressFn] = None,
        cancelled: Optional[CancelFn] = None,
        on_saved: Optional[Callable[[], None]] = None,
        folder: Optional[FolderId] = None,
        backend: Optional[SpamBackend] = None,
    ) -> int:
        """Load headers for one sender from the server without paging the folder.

        Matching messages are upserted into the cache. The folder's resume
        cursor, oldest/newest UID, and complete flag are left unchanged so a
        later Load More cannot skip a gap.
        """
        text = (query or "").strip()
        if not text:
            raise RuntimeError("Type a sender address or name to search the mail server.")
        active, account_key, chosen = self._operation_context(folder, backend)
        self._sync_uidvalidity(active, chosen, account_key)
        before = self.cache.get_sync_state(account_key, chosen.value)
        searcher = getattr(active, "search_from_query", None)
        if not callable(searcher):
            raise RuntimeError("This connection cannot search the mail server by sender.")
        known = self.cache.known_ids(account_key, chosen.value)
        saved_ids: set[str] = set()

        def _persist(messages) -> None:
            fresh = [item for item in messages if item.msg_id not in saved_ids]
            if not fresh:
                return
            self.cache.upsert_messages(account_key, chosen.value, fresh)
            saved_ids.update(item.msg_id for item in fresh)
            if on_saved:
                on_saved()

        messages = searcher(
            chosen,
            text,
            progress=progress,
            cancelled=cancelled,
            on_messages=_persist,
            skip_ids=known,
        )
        leftover = [item for item in messages if item.msg_id not in saved_ids]
        if leftover:
            self.cache.upsert_messages(account_key, chosen.value, leftover)
            saved_ids.update(item.msg_id for item in leftover)
            if on_saved:
                on_saved()
        after = self.cache.get_sync_state(account_key, chosen.value)
        # Search must never rewrite the paging cursor. If a future change did,
        # restore the snapshot so Load More still walks the folder without gaps.
        if (
            after.cursor.oldest_uid != before.cursor.oldest_uid
            or after.cursor.newest_uid != before.cursor.newest_uid
            or after.cursor.offset != before.cursor.offset
            or after.cursor.token != before.cursor.token
            or bool(after.complete) != bool(before.complete)
            or bool(after.cursor.complete) != bool(before.cursor.complete)
        ):
            self.cache.save_sync_state(
                account_key,
                chosen.value,
                before.cursor,
                estimated_total=before.estimated_total,
                complete=before.complete,
            )
        return len(messages)

    def get_message_body(
        self,
        msg_id: str,
        folder: Optional[FolderId] = None,
        backend: Optional[SpamBackend] = None,
    ) -> str:
        active, _account_key, chosen = self._operation_context(folder, backend)
        return active.get_message_body(chosen, msg_id)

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
        folder: Optional[FolderId] = None,
        backend: Optional[SpamBackend] = None,
    ) -> ResolvedDelete:
        active, account_key, chosen = self._operation_context(folder, backend)
        if any(is_untrustworthy_address(email) for email in sender_emails):
            raise RuntimeError(
                "One selected sender address could not be read reliably, so nothing was deleted."
            )
        uidvalidity = self.cache.get_sync_state(account_key, chosen.value).uidvalidity
        if scope is DeleteScope.LOADED:
            ids = self.cache.message_ids_for_senders(account_key, chosen.value, sender_emails)
            return ResolvedDelete(ids, chosen, account_key, uidvalidity, active)
        self._require_matching_uidvalidity(active, chosen, account_key)
        clearer = getattr(active, "clear_sender_uid_cache", None)
        if callable(clearer):
            clearer()
        ids: list[str] = []
        saved_ids: set[str] = set()

        def _persist(messages) -> None:
            fresh = [item for item in messages if item.msg_id not in saved_ids]
            if not fresh:
                return
            self.cache.upsert_messages(account_key, chosen.value, fresh)
            saved_ids.update(item.msg_id for item in fresh)

        previous_sink = getattr(active, "_sender_header_sink", None)
        try:
            active._sender_header_sink = _persist  # type: ignore[attr-defined]
            for email in sender_emails:
                found = active.search_all_sender_ids(
                    chosen, email, cancelled=cancelled, progress=progress
                )
                ids.extend(found)
        finally:
            active._sender_header_sink = previous_sink  # type: ignore[attr-defined]
            if callable(clearer):
                clearer()
        unique = list(dict.fromkeys(ids))
        self.ensure_headers_cached(
            unique,
            folder=chosen,
            backend=active,
            cancelled=cancelled,
            progress=progress,
        )
        return ResolvedDelete(unique, chosen, account_key, uidvalidity, active)

    def ensure_headers_cached(
        self,
        msg_ids: Sequence[str],
        folder: Optional[FolderId] = None,
        backend: Optional[SpamBackend] = None,
        cancelled: Optional[CancelFn] = None,
        progress: Optional[ProgressFn] = None,
    ) -> tuple[int, int]:
        """Fetch and cache headers for ids that are not stored yet.

        Returns ``(known_bytes, unknown_count)``. The folder paging cursor is
        not changed. A missing size is counted as unknown instead of treated
        as zero.
        """
        if not msg_ids:
            return 0, 0
        active, account_key, chosen = self._operation_context(folder, backend)
        wanted = [str(item) for item in dict.fromkeys(msg_ids)]
        cached = self.cache.messages_by_ids(account_key, chosen.value, wanted)
        missing = [msg_id for msg_id in wanted if msg_id not in cached]
        fetcher = getattr(active, "fetch_headers_for_uids", None)
        if missing and callable(fetcher):
            fetched_count = 0
            for start in range(0, len(missing), 400):
                if cancelled and cancelled():
                    break
                chunk = missing[start : start + 400]
                try:
                    loaded = fetcher(chosen, chunk)
                except Exception:
                    loaded = []
                if loaded:
                    self.cache.upsert_messages(account_key, chosen.value, loaded)
                fetched_count += len(chunk)
                if progress:
                    progress(
                        f"Loaded {fetched_count} / {len(missing)}...",
                        fetched_count,
                        len(missing),
                    )
            cached = self.cache.messages_by_ids(account_key, chosen.value, wanted)
        known_bytes = 0
        unknown = 0
        for msg_id in wanted:
            item = cached.get(msg_id)
            if item is None:
                unknown += 1
            else:
                known_bytes += int(item.size_bytes or 0)
        return known_bytes, unknown

    def delete_messages(
        self,
        msg_ids: Sequence[str] | ResolvedDelete,
        mode: DeleteMode,
        progress: Optional[ProgressFn] = None,
        cancelled: Optional[CancelFn] = None,
        resolved: Optional[ResolvedDelete] = None,
        keep_ids: Optional[Sequence[str]] = None,
    ) -> DeleteResult:
        if isinstance(msg_ids, ResolvedDelete):
            resolved = msg_ids
            msg_ids = resolved.ids
        captured = resolved.backend if resolved is not None else None
        backend, account_key, folder = self._operation_context(
            resolved.folder if resolved else None,
            captured if captured is not None else None,
        )
        if resolved and (
            resolved.account_key != account_key or resolved.folder != folder
        ):
            raise RuntimeError(
                "The delete list belongs to a different folder or account, so nothing was deleted."
            )
        kept = {str(item) for item in (keep_ids or []) if item}
        if kept:
            msg_ids = [msg_id for msg_id in msg_ids if str(msg_id) not in kept]
            if resolved is not None:
                resolved.ids = list(msg_ids)
        self._require_matching_uidvalidity(backend, folder, account_key)
        freed, _unknown_sizes = self.ensure_headers_cached(
            list(msg_ids),
            folder=folder,
            backend=backend,
            cancelled=cancelled,
            progress=progress,
        )
        stored = (
            resolved.uidvalidity
            if resolved and resolved.uidvalidity
            else self.cache.get_sync_state(account_key, folder.value).uidvalidity
        )
        result = backend.delete_ids(
            folder,
            list(msg_ids),
            mode,
            progress=progress,
            cancelled=cancelled,
            expected_uidvalidity=stored,
        )
        cache_ids = list(result.deleted_ids)
        moved = getattr(result, "moved_ids", None) or []
        for msg_id in moved:
            if msg_id not in cache_ids:
                cache_ids.append(msg_id)
        if cache_ids:
            self.cache.delete_messages(account_key, folder.value, cache_ids)
        if not result.freed_bytes:
            result.freed_bytes = freed if result.deleted else 0
        return result

    def status_summary(
        self,
        selected_senders: int = 0,
        selected_messages: int = 0,
        folder: Optional[FolderId] = None,
    ) -> str:
        folder_id = folder or self.folder
        if self.backend is not None:
            backend_name = self.backend.name
            account = self.backend.account_label()
        elif self.offline_account_key:
            backend_name = "Not connected"
            account = self.offline_account_label or self.offline_account_key
        else:
            backend_name = "Not connected"
            account = ""
        state = (
            self.cache.get_sync_state(self.account_key, folder_id.value)
            if self.account_key
            else None
        )
        indexed = (
            self.cache.count_messages(self.account_key, folder_id.value)
            if self.account_key
            else 0
        )
        senders = (
            len(self._all_sender_groups(folder_id))
            if self.account_key
            else 0
        )
        size = format_size_mb(
            self.cache.total_size_bytes(self.account_key, folder_id.value)
            if self.account_key
            else 0
        )
        estimate = ""
        if state and state.estimated_total:
            estimate = f" / ~{state.estimated_total} in folder"
        complete = "index complete" if state and state.complete else "index partial"
        selection = ""
        if selected_senders:
            selection = f"  |  Selected {selected_senders} sender(s), {selected_messages} message(s)"
        account_bit = f" ({account})" if account else ""
        return (
            f"{backend_name}{account_bit}  |  {folder_id.label}  |  "
            f"{indexed} indexed{estimate}  |  {senders} senders  |  {size}  |  {complete}"
            f"{selection}"
        )
