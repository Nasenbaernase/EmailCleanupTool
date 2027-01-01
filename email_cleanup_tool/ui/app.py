"""Classic three-pane desktop mail client UI."""

from __future__ import annotations

import queue
import re
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Optional

from ..backends.base import MissingOAuthDependencies, oauth_packages_available
from ..backends.demo import DemoBackend
from ..backends.gmail_imap import GmailImapOAuthBackend
from ..backends.imap import ImapBackend
from ..controller import SpamCleanerController
from ..headers import format_display_date, format_message_size, format_size_mb
from ..headers import is_untrustworthy_address
from ..oauth import saved_token_can_reconnect
from ..paths import default_imap_token_path
from ..settings import (
    forget_imap_password,
    forget_last_account,
    load_imap_password,
    load_last_account,
    save_last_account,
    store_imap_password,
)
from ..models import (
    DEFAULT_PAGE_SIZE,
    MESSAGE_LIST_LIMIT,
    DeleteMode,
    DeleteScope,
    FolderId,
    SortKey,
)
from .dialogs import ConnectionDialog, DeleteConfirmDialog, confirm_exact_delete
from .styles import COLORS, apply_style

ALL_SENDERS_IID = "__all_senders__"
# Incremental chunk saves can arrive faster than a full pane rebuild.
# Coalesce those refreshes and paint at most this often while a load runs.
VIEW_REFRESH_MIN_INTERVAL_S = 0.4
SEARCH_DEBOUNCE_MS = 200
# Progressbar paints are cheap, but a 500k preload can post thousands of
# updates. Keep the latest numbers and redraw at most this often.
PROGRESS_BAR_MIN_INTERVAL_S = 0.08
_LOADED_PROGRESS_RE = re.compile(r"Loaded\s+(\d+)\s*/\s*(\d+)", re.IGNORECASE)
_DELETED_PROGRESS_RE = re.compile(r"Deleted\s+(\d+)\s*/\s*(\d+)", re.IGNORECASE)


def _as_nonneg_int(value) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def progress_bar_percent(current, total) -> Optional[float]:
    """Return 0-100 when a positive total is known, otherwise None."""
    current_n = _as_nonneg_int(current) or 0
    total_n = _as_nonneg_int(total)
    if not total_n:
        return None
    if current_n > total_n:
        current_n = total_n
    return 100.0 * current_n / total_n


def bar_counts_from_progress(
    message: str,
    current,
    total,
    *,
    mode: str = "",
    indexed: Optional[int] = None,
    folder_total: Optional[int] = None,
) -> tuple[Optional[int], Optional[int]]:
    """Choose the numerator and denominator for the graphical progress bar.

    Pre-load Index uses indexed headers versus the folder size when that size
    is known. IMAP reports the folder EXISTS count as ``total`` even while a
    single page is downloading, so Refresh / Load More prefer the
    ``Loaded X / Y`` page counts already shown in the status line.
    """
    if mode == "preload":
        numerator = _as_nonneg_int(indexed)
        if numerator is None:
            numerator = _as_nonneg_int(current) or 0
        denominator = _as_nonneg_int(folder_total) or _as_nonneg_int(total)
        if denominator and numerator > denominator:
            denominator = numerator
        return numerator, denominator

    loaded = _LOADED_PROGRESS_RE.search(message or "")
    if loaded:
        return int(loaded.group(1)), int(loaded.group(2))
    deleted = _DELETED_PROGRESS_RE.search(message or "")
    if deleted:
        return int(deleted.group(1)), int(deleted.group(2))
    return _as_nonneg_int(current), _as_nonneg_int(total)


class SpamCleanerApp:
    """Classic three-pane mail client: senders | messages | reading pane.

    Network work runs on a daemon thread. Progress and completion are posted
    to a queue and applied on the Tk thread in ``_poll_queue``.
    """

    def __init__(self, root: tk.Tk, controller: Optional[SpamCleanerController] = None) -> None:
        self.root = root
        self.controller = controller or SpamCleanerController()
        self.root.title("Email Cleanup Tool")
        self.root.geometry("1280x800")
        self.root.minsize(960, 640)
        apply_style(self.root)

        self._ui_queue: queue.Queue = queue.Queue()
        self._worker: Optional[threading.Thread] = None
        self._cancel = threading.Event()
        self._busy = False
        self._selected_message_id: Optional[str] = None
        self._kept_ids: set[str] = set()
        self._body_cache: dict[str, str] = {}
        self._last_view_refresh = 0.0
        self._last_refresh_duration = 0.0
        self._view_refresh_pending = False
        self._interactive_refresh_pending = False
        self._selection_refresh_pending = False
        self._view_refresh_running = False
        self._view_generation = 0
        self._suppress_sender_select = False
        self._painted_selection: tuple[str, ...] = ()
        self._painted_folder = None
        self._painted_account = ""
        self._search_after: Optional[str] = None
        self._progress_mode = ""
        self._progress_bar_shown = False
        self._progress_bar_indeterminate = False
        self._last_progress_bar_paint = 0.0
        self._pending_progress_bar: Optional[tuple[Optional[int], Optional[int]]] = None

        self.folder_var = tk.StringVar(value="Inbox")
        self.page_size_var = tk.StringVar(value=str(DEFAULT_PAGE_SIZE))
        self.search_var = tk.StringVar()
        self.server_search_var = tk.StringVar()
        self.message_keyword_var = tk.StringVar()
        self.sort_var = tk.StringVar(value="Highest email count")
        self.delete_mode_var = tk.StringVar(value=DeleteMode.TRASH.label)
        self.status_var = tk.StringVar(value="Not connected")
        self.progress_var = tk.StringVar(value="")

        self._build_toolbar()
        self._build_status()
        self._build_progress_bar()
        self._build_panes()
        self._bind_shortcuts()
        self.search_var.trace_add("write", self._on_search_typed)
        self.message_keyword_var.trace_add("write", self._on_message_keyword_typed)
        self._message_keyword_after: Optional[str] = None
        self.root.after(80, self._poll_queue)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._set_busy(False)
        self._hide_progress_bar()
        self._restore_last_account()
        self._update_status()

    # ------------------------------------------------------------------ UI
    def _build_toolbar(self) -> None:
        bar = ttk.Frame(self.root, style="Toolbar.TFrame", padding=(8, 6))
        bar.pack(side="top", fill="x")

        self.btn_connect = ttk.Button(bar, text="Connect / Account", command=self.open_connect_dialog)
        self.btn_reconnect = ttk.Button(bar, text="Reconnect", command=self.reconnect_last_account)
        self.btn_refresh = ttk.Button(bar, text="Refresh", command=self.refresh_new_mail)
        self.btn_load_more = ttk.Button(bar, text="Load More", command=self.load_more)
        self.btn_preload = ttk.Button(bar, text="Pre-load Index", command=self.preload_index)
        self.btn_stop = ttk.Button(bar, text="Stop / Cancel", command=self.cancel_work)
        self.btn_delete = ttk.Button(bar, text="Delete All from Sender(s)", command=self.delete_selected)

        for widget in (
            self.btn_connect,
            self.btn_reconnect,
            self.btn_refresh,
            self.btn_load_more,
            self.btn_preload,
            self.btn_stop,
            self.btn_delete,
        ):
            widget.pack(side="left", padx=(0, 6))

        ttk.Label(bar, text="Delete:", style="Toolbar.TLabel").pack(side="left", padx=(8, 4))
        self.delete_mode = ttk.Combobox(
            bar,
            textvariable=self.delete_mode_var,
            values=(DeleteMode.TRASH.label, DeleteMode.PERMANENT.label),
            state="readonly",
            width=32,
        )
        self.delete_mode.pack(side="left")

        ttk.Label(bar, text="Folder:", style="Toolbar.TLabel").pack(side="left", padx=(10, 4))
        self.folder_combo = ttk.Combobox(
            bar,
            textvariable=self.folder_var,
            values=("Inbox", "Spam"),
            state="readonly",
            width=8,
        )
        self.folder_combo.pack(side="left")
        self.folder_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_folder_changed())

        ttk.Label(bar, text="Headers:", style="Toolbar.TLabel").pack(side="left", padx=(10, 4))
        self.page_size_entry = ttk.Entry(bar, textvariable=self.page_size_var, width=7)
        self.page_size_entry.pack(side="left")
        self.page_size_entry.bind("<Return>", lambda _e: self.apply_header_limit())
        self.btn_header_ok = ttk.Button(bar, text="OK", width=4, command=self.apply_header_limit)
        self.btn_header_ok.pack(side="left", padx=(4, 0))

        search_wrap = ttk.Frame(bar, style="Toolbar.TFrame")
        search_wrap.pack(side="right")
        ttk.Label(search_wrap, text="Quick Filter:", style="Toolbar.TLabel").pack(side="left", padx=(0, 4))
        self.search_entry = ttk.Entry(search_wrap, textvariable=self.search_var, width=28)
        self.search_entry.pack(side="left")

        filter_bar = ttk.Frame(self.root, padding=(8, 4))
        filter_bar.pack(side="top", fill="x")
        ttk.Label(filter_bar, text="Sort senders:").pack(side="left")
        sort = ttk.Combobox(
            filter_bar,
            textvariable=self.sort_var,
            values=(
                "Highest email count",
                "Largest size (MB)",
                "Most recent date",
                "Sender name (A–Z)",
            ),
            state="readonly",
            width=24,
        )
        sort.pack(side="left", padx=(6, 12))
        sort.bind("<<ComboboxSelected>>", lambda _e: self._on_sort_changed())
        ttk.Label(
            filter_bar,
            text="Counts and sizes reflect headers indexed so far. Use Pre-load Index for a full mailbox.",
            style="Muted.TLabel",
        ).pack(side="left")
        ttk.Label(filter_bar, text="Find sender on server:").pack(side="left", padx=(16, 4))
        self.server_search_entry = ttk.Entry(filter_bar, textvariable=self.server_search_var, width=28)
        self.server_search_entry.pack(side="left")
        self.server_search_entry.bind("<Return>", lambda _e: self.search_sender_on_server())
        self.btn_server_search = ttk.Button(
            filter_bar, text="Search server", command=self.search_sender_on_server
        )
        self.btn_server_search.pack(side="left", padx=(4, 0))

    def _build_panes(self) -> None:
        outer = ttk.PanedWindow(self.root, orient="horizontal")
        outer.pack(fill="both", expand=True, padx=6, pady=(0, 4))
        self._panes = outer

        left = ttk.Frame(outer)
        right = ttk.PanedWindow(outer, orient="vertical")
        outer.add(left, weight=1)
        outer.add(right, weight=3)

        ttk.Label(left, text="Senders", font=("Segoe UI", 10, "bold")).pack(anchor="w", padx=4, pady=(2, 4))
        sender_wrap = ttk.Frame(left)
        sender_wrap.pack(fill="both", expand=True)
        columns = ("email", "name", "count", "size", "date")
        self.sender_tree = ttk.Treeview(
            sender_wrap,
            columns=columns,
            show="headings",
            selectmode="extended",
        )
        headings = {
            "email": "Sender Email",
            "name": "Display Name",
            "count": "Count",
            "size": "Size (MB)",
            "date": "Latest Date",
        }
        widths = {"email": 180, "name": 130, "count": 60, "size": 90, "date": 120}
        for col in columns:
            self.sender_tree.heading(col, text=headings[col], command=lambda c=col: self._sort_senders_by_column(c))
            self.sender_tree.column(col, width=widths[col], stretch=col in {"email", "name"})
        sender_scroll = ttk.Scrollbar(sender_wrap, orient="vertical", command=self.sender_tree.yview)
        self.sender_tree.configure(yscrollcommand=sender_scroll.set)
        self.sender_tree.pack(side="left", fill="both", expand=True)
        sender_scroll.pack(side="right", fill="y")
        self.sender_tree.tag_configure("odd", background=COLORS["pane"])
        self.sender_tree.tag_configure("even", background=COLORS["stripe"])
        self.sender_tree.tag_configure("all", background="#e8f0fe")
        self.sender_tree.bind("<<TreeviewSelect>>", lambda _e: self._on_sender_selected())

        top_right = ttk.Frame(right)
        bottom_right = ttk.Frame(right)
        right.add(top_right, weight=2)
        right.add(bottom_right, weight=2)

        ttk.Label(top_right, text="Messages", font=("Segoe UI", 10, "bold")).pack(anchor="w", padx=4, pady=(2, 4))
        msg_tools = ttk.Frame(top_right)
        msg_tools.pack(fill="x", padx=4, pady=(0, 4))
        ttk.Label(msg_tools, text="Keyword:").pack(side="left")
        self.message_keyword_entry = ttk.Entry(msg_tools, textvariable=self.message_keyword_var, width=24)
        self.message_keyword_entry.pack(side="left", padx=(4, 8))
        self.btn_keep_all = ttk.Button(msg_tools, text="Select all", command=self.select_all_keep)
        self.btn_keep_all.pack(side="left", padx=(0, 4))
        self.btn_keep_none = ttk.Button(msg_tools, text="Deselect all", command=self.deselect_all_keep)
        self.btn_keep_none.pack(side="left")
        ttk.Label(
            msg_tools,
            text="Checked messages are kept and will not be deleted.",
            style="Muted.TLabel",
        ).pack(side="left", padx=(10, 0))
        msg_wrap = ttk.Frame(top_right)
        msg_wrap.pack(fill="both", expand=True)
        msg_cols = ("keep", "subject", "from", "date", "size")
        self.message_tree = ttk.Treeview(msg_wrap, columns=msg_cols, show="headings", selectmode="browse")
        msg_headings = {"keep": "Keep", "subject": "Subject", "from": "From", "date": "Date", "size": "Size"}
        msg_widths = {"keep": 50, "subject": 360, "from": 220, "date": 140, "size": 90}
        for col in msg_cols:
            self.message_tree.heading(col, text=msg_headings[col], command=lambda c=col: self._sort_messages_by_column(c))
            self.message_tree.column(col, width=msg_widths[col], stretch=col in {"subject", "from"}, anchor="center" if col == "keep" else "w")
        msg_scroll = ttk.Scrollbar(msg_wrap, orient="vertical", command=self.message_tree.yview)
        self.message_tree.configure(yscrollcommand=msg_scroll.set)
        self.message_tree.pack(side="left", fill="both", expand=True)
        msg_scroll.pack(side="right", fill="y")
        self.message_tree.tag_configure("odd", background=COLORS["pane"])
        self.message_tree.tag_configure("even", background=COLORS["stripe"])
        self.message_tree.bind("<<TreeviewSelect>>", lambda _e: self._on_message_selected())
        self.message_tree.bind("<Button-1>", self._on_message_click)

        header = ttk.Frame(bottom_right, padding=(8, 6))
        header.pack(fill="x")
        self.preview_subject = ttk.Label(header, text="Select a message to preview", style="Header.TLabel")
        self.preview_subject.pack(anchor="w")
        self.preview_from = ttk.Label(header, text="", style="Preview.TLabel")
        self.preview_from.pack(anchor="w")
        self.preview_date = ttk.Label(header, text="", style="PreviewMuted.TLabel")
        self.preview_date.pack(anchor="w")
        self.preview_size = ttk.Label(header, text="", style="PreviewMuted.TLabel")
        self.preview_size.pack(anchor="w")

        preview_wrap = ttk.Frame(bottom_right)
        preview_wrap.pack(fill="both", expand=True, padx=6, pady=(0, 6))
        self.preview_text = tk.Text(
            preview_wrap,
            wrap="word",
            state="disabled",
            relief="solid",
            borderwidth=1,
            font=("Segoe UI", 10),
            background=COLORS["pane"],
            foreground=COLORS["text"],
        )
        preview_scroll = ttk.Scrollbar(preview_wrap, orient="vertical", command=self.preview_text.yview)
        self.preview_text.configure(yscrollcommand=preview_scroll.set)
        self.preview_text.pack(side="left", fill="both", expand=True)
        preview_scroll.pack(side="right", fill="y")

    def _build_status(self) -> None:
        bar = ttk.Frame(self.root, style="Status.TFrame", padding=(8, 4))
        bar.pack(side="bottom", fill="x")
        self._status_bar = bar
        ttk.Label(bar, textvariable=self.status_var, style="Status.TLabel").pack(side="left")
        ttk.Label(bar, textvariable=self.progress_var, style="Status.TLabel").pack(side="right")

    def _build_progress_bar(self) -> None:
        wrap = ttk.Frame(self.root, style="Status.TFrame", padding=(8, 2))
        self._progress_bar_frame = wrap
        self.progress_bar = ttk.Progressbar(
            wrap,
            orient="horizontal",
            mode="determinate",
            maximum=100,
            value=0,
        )
        self.progress_bar.pack(fill="x")
        # Hidden until a load or delete starts.

    def _bind_shortcuts(self) -> None:
        self.root.bind("<F5>", lambda _e: self.refresh_new_mail())
        self.root.bind("<Delete>", lambda _e: self.delete_selected())
        self.root.bind("<Control-f>", lambda _e: self.search_entry.focus_set())
        self.root.bind("<Control-F>", lambda _e: self.search_entry.focus_set())
        self.root.bind("<Escape>", lambda _e: self.cancel_work())

    # -------------------------------------------------------------- helpers
    def _current_folder(self) -> FolderId:
        return FolderId.INBOX if self.folder_var.get() == "Inbox" else FolderId.SPAM

    def _current_delete_mode(self) -> DeleteMode:
        if self.delete_mode_var.get().startswith("Permanently"):
            return DeleteMode.PERMANENT
        return DeleteMode.TRASH

    def _sort_key_from_label(self) -> SortKey:
        label = self.sort_var.get()
        if label.startswith("Largest"):
            return SortKey.SIZE_DESC
        if label.startswith("Most recent"):
            return SortKey.DATE_DESC
        if label.startswith("Sender name"):
            return SortKey.SENDER_ASC
        return SortKey.COUNT_DESC

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        state = "disabled" if busy else "normal"
        for button in (
            self.btn_connect,
            getattr(self, "btn_reconnect", None),
            self.btn_refresh,
            self.btn_load_more,
            self.btn_preload,
            self.btn_delete,
            getattr(self, "btn_server_search", None),
        ):
            if button is not None:
                button.configure(state=state)
        self.btn_stop.configure(state="normal" if busy else "disabled")
        if hasattr(self, "folder_combo"):
            self.folder_combo.configure(state="disabled" if busy else "readonly")

    def _update_status(self) -> None:
        selected = self._selected_sender_emails()
        query = self.search_var.get()
        selected_messages = self.controller.selected_message_count(
            selected or None, query=query, keyword=self.message_keyword_var.get()
        )
        shown = len(self.message_tree.get_children())
        summary = self.controller.status_summary(len(selected), selected_messages)
        if selected_messages > shown:
            summary += f"  |  Showing first {shown} of {selected_messages}"
        self.status_var.set(summary)

    def _request_refresh(self) -> None:
        """Ask the Tk thread to rebuild the panes after a cache write."""
        self._ui_queue.put(("refresh", None))

    def _on_search_typed(self, *_args) -> None:
        if self._search_after is not None:
            try:
                self.root.after_cancel(self._search_after)
            except Exception:
                pass
        self._search_after = self.root.after(SEARCH_DEBOUNCE_MS, self._start_interactive_view_refresh)

    def _on_message_keyword_typed(self, *_args) -> None:
        if self._message_keyword_after is not None:
            try:
                self.root.after_cancel(self._message_keyword_after)
            except Exception:
                pass
        self._message_keyword_after = self.root.after(
            SEARCH_DEBOUNCE_MS, self._start_keyword_refresh
        )

    def _start_keyword_refresh(self) -> None:
        self._message_keyword_after = None
        self._start_background_view_refresh(interactive=True, selection_only=True)

    def _refresh_interval(self) -> float:
        # Leave the Tk thread free for at least as long as the last rebuild took.
        return max(VIEW_REFRESH_MIN_INTERVAL_S, float(self._last_refresh_duration) * 2.0)

    def _begin_view_generation(self) -> int:
        self._view_generation += 1
        return self._view_generation

    def _start_interactive_view_refresh(self) -> None:
        self._search_after = None
        self._start_background_view_refresh(interactive=True)

    def _apply_view_refresh(self, *, force: bool) -> None:
        now = time.monotonic()
        if (
            not force
            and self._busy
            and self._last_view_refresh
            and (now - self._last_view_refresh) < self._refresh_interval()
        ):
            self._view_refresh_pending = True
            return
        # Heavy cache scans stay off the Tk thread, including after a load ends.
        self._start_background_view_refresh(interactive=not self._busy)

    def _view_snapshot(self) -> dict:
        selected = set(self.sender_tree.selection())
        senders = self._selected_sender_emails()
        return {
            "query": self.search_var.get(),
            "message_keyword": self.message_keyword_var.get(),
            "sort_key": self._sort_key_from_label(),
            "sender_emails": senders,
            "message_sort_column": self.controller.message_sort_column,
            "message_sort_desc": self.controller.message_sort_desc,
            "folder": self.controller.folder,
            "account_key": self.controller.account_key,
        }

    def _compute_view_model(self, snapshot: dict) -> dict:
        # Use only the immutable snapshot. Do not write controller.query/sort
        # from a background thread.
        groups = self.controller.cached_sender_groups(
            query=snapshot["query"],
            sort_key=snapshot["sort_key"],
            folder=snapshot["folder"],
        )
        visible = {group.email for group in groups}
        sender_emails = [email for email in snapshot["sender_emails"] if email in visible]
        folder = snapshot["folder"]
        total_count = (
            self.controller.cache.count_messages(snapshot["account_key"], folder.value)
            if snapshot["account_key"]
            else 0
        )
        total_size = (
            self.controller.cache.total_size_bytes(snapshot["account_key"], folder.value)
            if snapshot["account_key"]
            else 0
        )
        messages = self.controller.cached_messages(
            sender_emails or None,
            query=snapshot["query"],
            folder=folder,
            order_column=snapshot["message_sort_column"],
            descending=snapshot["message_sort_desc"],
            keyword=snapshot.get("message_keyword") or "",
        )
        selected_messages = self._selected_count_for_view(
            sender_emails, snapshot["query"], messages, snapshot.get("message_keyword") or ""
        )
        status = self.controller.status_summary(
            len(sender_emails), selected_messages, folder=folder
        )
        if selected_messages > len(messages):
            status += f"  |  Showing first {len(messages)} of {selected_messages}"
        return {
            "generation": snapshot["generation"],
            "account_key": snapshot["account_key"],
            "groups": groups,
            "total_count": total_count,
            "total_size": total_size,
            "messages": messages,
            "sender_emails": sender_emails,
            "status": status,
            "query": snapshot["query"],
            "message_keyword": snapshot.get("message_keyword") or "",
            "sort_key": snapshot["sort_key"],
            "folder": folder,
            "message_sort_column": snapshot["message_sort_column"],
            "message_sort_desc": snapshot["message_sort_desc"],
        }

    def _model_matches_ui(self, model: dict) -> bool:
        folder = model.get("folder")
        return (
            (model.get("query") or "") == self.search_var.get()
            and (model.get("message_keyword") or "") == self.message_keyword_var.get()
            and model.get("sort_key") == self._sort_key_from_label()
            and folder == self.controller.folder
            and model.get("message_sort_column") == self.controller.message_sort_column
            and bool(model.get("message_sort_desc")) == bool(self.controller.message_sort_desc)
        )

    def _compute_selection_model(self, snapshot: dict) -> dict:
        """Reload only the message pane and status for the current sender selection."""
        folder = snapshot["folder"]
        sender_emails = list(snapshot["sender_emails"])
        messages = self.controller.cached_messages(
            sender_emails or None,
            query=snapshot["query"],
            folder=folder,
            order_column=snapshot["message_sort_column"],
            descending=snapshot["message_sort_desc"],
            keyword=snapshot.get("message_keyword") or "",
        )
        selected_messages = self._selected_count_for_view(
            sender_emails, snapshot["query"], messages, snapshot.get("message_keyword") or ""
        )
        status = self.controller.status_summary(
            len(sender_emails), selected_messages, folder=folder
        )
        if selected_messages > len(messages):
            status += f"  |  Showing first {len(messages)} of {selected_messages}"
        return {
            "generation": snapshot["generation"],
            "account_key": snapshot["account_key"],
            "selection_only": True,
            "groups": None,
            "total_count": 0,
            "total_size": 0,
            "messages": messages,
            "sender_emails": sender_emails,
            "status": status,
            "query": snapshot["query"],
            "message_keyword": snapshot.get("message_keyword") or "",
            "sort_key": snapshot["sort_key"],
            "folder": folder,
            "message_sort_column": snapshot["message_sort_column"],
            "message_sort_desc": snapshot["message_sort_desc"],
        }

    def _selected_count_for_view(self, sender_emails, query, messages, keyword="") -> int:
        """Avoid a second full-folder count when the pane is not capped."""
        if len(messages) < MESSAGE_LIST_LIMIT:
            return len(messages)
        return self.controller.selected_message_count(
            sender_emails or None, query=query, keyword=keyword
        )

    def _start_background_view_refresh(
        self, *, interactive: bool = False, selection_only: bool = False
    ) -> None:
        if self._view_refresh_running:
            if interactive and selection_only and not self._interactive_refresh_pending:
                self._selection_refresh_pending = True
            elif interactive:
                self._interactive_refresh_pending = True
                self._selection_refresh_pending = False
            else:
                self._view_refresh_pending = True
            return
        self._view_refresh_running = True
        # A sender-only reload must not drop a pending full sender-list refresh.
        if not selection_only:
            self._view_refresh_pending = False
        snapshot = self._view_snapshot()
        snapshot["generation"] = self._begin_view_generation()
        snapshot["selection_only"] = selection_only
        started = time.monotonic()

        def work() -> None:
            try:
                if snapshot.get("selection_only"):
                    model = self._compute_selection_model(snapshot)
                else:
                    model = self._compute_view_model(snapshot)
                model["started"] = started
                self._ui_queue.put(("views", model))
            except Exception as exc:
                self._ui_queue.put(("views_error", str(exc)))

        threading.Thread(target=work, daemon=True).start()

    def _finish_background_view_refresh(self) -> None:
        self._view_refresh_running = False
        if self._interactive_refresh_pending:
            self._interactive_refresh_pending = False
            self._selection_refresh_pending = False
            self._start_background_view_refresh(interactive=True)
            return
        if self._selection_refresh_pending:
            self._selection_refresh_pending = False
            self._start_background_view_refresh(interactive=True, selection_only=True)
            return
        # Load-driven refreshes stay on the adaptive throttle. The poll loop
        # will start the next one when the interval has elapsed.

    def _apply_view_model(self, model: dict, *, background: bool = False) -> None:
        stale = model.get("generation") != self._view_generation or not self._model_matches_ui(model)
        if stale:
            if background:
                if not self._model_matches_ui(model):
                    self._interactive_refresh_pending = True
                self._finish_background_view_refresh()
            return
        started = time.monotonic()
        # Keep the selection the user has now. A stale snapshot must never
        # change which senders Delete would act on.
        if not model.get("selection_only"):
            current_selection = set(self.sender_tree.selection())
            for item in self.sender_tree.get_children():
                self.sender_tree.delete(item)
            self.sender_tree.insert(
                "",
                "end",
                iid=ALL_SENDERS_IID,
                values=("All Senders", "", str(model["total_count"]), format_size_mb(model["total_size"]), ""),
                tags=("all",),
            )
            for index, group in enumerate(model["groups"] or []):
                tag = "even" if index % 2 else "odd"
                self.sender_tree.insert(
                    "",
                    "end",
                    iid=group.email,
                    values=(
                        group.email,
                        group.display_name,
                        str(group.count),
                        format_size_mb(group.size_bytes),
                        format_display_date(group.latest_date),
                    ),
                    tags=(tag,),
                )
            restore = [iid for iid in current_selection if self.sender_tree.exists(iid)]
            self._suppress_sender_select = True
            try:
                if restore:
                    self.sender_tree.selection_set(restore)
                elif self.sender_tree.exists(ALL_SENDERS_IID):
                    self.sender_tree.selection_set(ALL_SENDERS_IID)
                self._painted_selection = tuple(self.sender_tree.selection())
            finally:
                self._suppress_sender_select = False
        self.controller.query = model.get("query") or ""
        self.controller.message_keyword = model.get("message_keyword") or ""
        if model.get("sort_key") is not None:
            self.controller.sort_key = model["sort_key"]
        painted_senders = self._selected_sender_emails()
        self._painted_folder = model.get("folder")
        self._painted_account = model.get("account_key") or ""
        if painted_senders != list(model.get("sender_emails") or []):
            # Do not paint messages for a selection the user has already left.
            self._selection_refresh_pending = True
            self._clear_message_pane()
        else:
            self._paint_messages(model["messages"])
            self.status_var.set(model["status"])
        finished = time.monotonic()
        started_at = float(model.get("started") or started)
        self._last_refresh_duration = finished - started_at
        self._last_view_refresh = finished
        if background:
            self._finish_background_view_refresh()

    def _poll_queue(self) -> None:
        saw_refresh = False
        force_refresh = False
        latest_progress = None
        saw_progress = False
        try:
            while True:
                kind, payload = self._ui_queue.get_nowait()
                if kind == "preview":
                    cache_key, msg_id, body = payload
                    self._apply_loaded_body(cache_key, msg_id, body)
                    continue
                if kind == "progress":
                    latest_progress = payload
                    saw_progress = True
                    continue
                if saw_progress:
                    self._apply_progress_payload(latest_progress)
                    latest_progress = None
                    saw_progress = False
                if kind == "done":
                    self._set_busy(False)
                    self.progress_var.set(payload or "")
                    self._hide_progress_bar()
                    force_refresh = True
                elif kind == "error":
                    self._set_busy(False)
                    self.progress_var.set("")
                    self._hide_progress_bar()
                    messagebox.showerror("Operation failed", str(payload), parent=self.root)
                    force_refresh = True
                elif kind == "info":
                    messagebox.showinfo("Email Cleanup Tool", str(payload), parent=self.root)
                elif kind == "refresh":
                    saw_refresh = True
                elif kind == "views":
                    self._apply_view_model(payload, background=True)
                elif kind == "views_error":
                    self._finish_background_view_refresh()
        except queue.Empty:
            pass
        if saw_progress:
            self._apply_progress_payload(latest_progress)
        elif self._pending_progress_bar is not None and self._busy:
            self._paint_progress_bar(*self._pending_progress_bar)
        if force_refresh:
            # Paint the finished state off the Tk thread, with the same
            # stale-result checks as other background refreshes.
            self._start_background_view_refresh(interactive=True)
        elif self._interactive_refresh_pending and not self._view_refresh_running:
            self._interactive_refresh_pending = False
            self._selection_refresh_pending = False
            self._start_background_view_refresh(interactive=True)
        elif self._selection_refresh_pending and not self._view_refresh_running:
            self._selection_refresh_pending = False
            self._start_background_view_refresh(interactive=True, selection_only=True)
        elif saw_refresh or self._view_refresh_pending:
            self._apply_view_refresh(force=False)
        self.root.after(80, self._poll_queue)

    def _run_background(self, work, done_message: str = "") -> None:
        if self._busy:
            return
        self._cancel.clear()
        self._set_busy(True)
        self.progress_var.set("Working…")
        self._last_progress_bar_paint = 0.0
        self._pending_progress_bar = None
        self._show_progress_bar(indeterminate=True)

        def runner() -> None:
            try:
                work()
                self._ui_queue.put(("done", done_message))
            except MissingOAuthDependencies as exc:
                self._ui_queue.put(("error", str(exc)))
            except Exception as exc:
                self._ui_queue.put(("error", str(exc)))

        self._worker = threading.Thread(target=runner, daemon=True)
        self._worker.start()

    def _progress(self, message: str, current: int, total: Optional[int]) -> None:
        if total:
            text = f"{message}" if "Loaded" in message or "/" in message else f"{message} ({current} / {total})"
        else:
            text = message
        # Prefer the live "Loaded X / Y..." phrasing from backends.
        if total and "Loaded" not in message:
            text = f"Loaded {current} / {total}..."
        indexed = None
        folder_total = None
        if self._progress_mode == "preload":
            try:
                indexed = self.controller.indexed_count()
                state = self.controller.sync_state()
                if state and state.estimated_total:
                    folder_total = int(state.estimated_total)
            except Exception:
                indexed = None
                folder_total = None
        bar_current, bar_total = bar_counts_from_progress(
            message,
            current,
            total,
            mode=self._progress_mode,
            indexed=indexed,
            folder_total=folder_total,
        )
        self._ui_queue.put(
            (
                "progress",
                {
                    "text": text if "Loaded" in message or "/" in message else text,
                    "current": bar_current,
                    "total": bar_total,
                },
            )
        )

    def _apply_progress_payload(self, payload) -> None:
        if isinstance(payload, dict):
            self.progress_var.set(payload.get("text") or "")
            if self._busy:
                self._paint_progress_bar(payload.get("current"), payload.get("total"))
            return
        self.progress_var.set(payload)

    def _show_progress_bar(self, *, indeterminate: bool = False) -> None:
        if not self._progress_bar_shown:
            # Insert above the expanding panes so the bar actually gets height.
            # Packing after the panes leaves no cavity and the bar stays unmapped.
            self._progress_bar_frame.pack(side="bottom", fill="x", before=self._panes)
            self._progress_bar_shown = True
        if indeterminate:
            self._set_progress_bar_indeterminate(True)
        self.root.update_idletasks()

    def _hide_progress_bar(self) -> None:
        self._pending_progress_bar = None
        self._progress_mode = ""
        self._set_progress_bar_indeterminate(False)
        try:
            self.progress_bar.configure(mode="determinate", maximum=100, value=0)
        except tk.TclError:
            pass
        if self._progress_bar_shown:
            self._progress_bar_frame.pack_forget()
            self._progress_bar_shown = False

    def _set_progress_bar_indeterminate(self, enabled: bool) -> None:
        if enabled:
            if not self._progress_bar_indeterminate:
                try:
                    self.progress_bar.stop()
                except tk.TclError:
                    pass
                self.progress_bar.configure(mode="indeterminate", maximum=100)
                self.progress_bar.start(12)
                self._progress_bar_indeterminate = True
            return
        if self._progress_bar_indeterminate:
            try:
                self.progress_bar.stop()
            except tk.TclError:
                pass
            self._progress_bar_indeterminate = False
        try:
            self.progress_bar.configure(mode="determinate", maximum=100)
        except tk.TclError:
            pass

    def _paint_progress_bar(self, current, total) -> None:
        now = time.monotonic()
        percent = progress_bar_percent(current, total)
        # Always paint the first determinate value and the final 100% so a
        # short Demo load still shows movement. Intermediate paints wait.
        final = percent is not None and percent >= 100.0
        if (
            self._last_progress_bar_paint
            and not final
            and (now - self._last_progress_bar_paint) < PROGRESS_BAR_MIN_INTERVAL_S
        ):
            self._pending_progress_bar = (current, total)
            return
        self._pending_progress_bar = None
        self._last_progress_bar_paint = now
        if not self._progress_bar_shown:
            self._show_progress_bar(indeterminate=percent is None)
        if percent is None:
            self._set_progress_bar_indeterminate(True)
            return
        self._set_progress_bar_indeterminate(False)
        self.progress_bar.configure(mode="determinate", maximum=100, value=percent)

    def cancel_work(self) -> None:
        if self._busy:
            self._cancel.set()
            self.progress_var.set("Stopping…")

    # ----------------------------------------------------------- connection
    def _settings_cache_path(self):
        return self.controller.cache.path

    def _restore_last_account(self) -> None:
        saved = load_last_account(self._settings_cache_path())
        if not saved:
            return
        folder_label = str(saved.get("folder") or "Inbox")
        if folder_label.upper() == "SPAM" or folder_label == "Spam":
            self.folder_var.set("Spam")
            self.controller.folder = FolderId.SPAM
        else:
            self.folder_var.set("Inbox")
            self.controller.folder = FolderId.INBOX
        account_key = str(saved.get("account_key") or "")
        if not account_key:
            mode = str(saved.get("mode") or "")
            if mode.startswith("Demo"):
                account_key = "demo"
            elif mode.startswith("IMAP"):
                host = str(saved.get("host") or "").lower()
                user = str(saved.get("username") or "").lower()
                if host and user:
                    account_key = f"imap:{host}:{user}"
        self.controller.offline_account_key = account_key
        self.controller.offline_account_label = str(
            saved.get("account_label") or saved.get("username") or account_key
        )
        if account_key:
            self._start_background_view_refresh(interactive=True)
        self.root.after(120, self._maybe_auto_connect)

    def _maybe_auto_connect(self) -> None:
        if self._busy or self.controller.backend:
            return
        saved = load_last_account(self._settings_cache_path())
        if not saved:
            return
        mode = str(saved.get("mode") or "")
        if mode.startswith("Demo"):
            self.reconnect_last_account()
            return
        if mode.startswith("Gmail"):
            credentials = str(saved.get("credentials") or "")
            token = str(default_imap_token_path(credentials or None))
            try:
                ready = bool(credentials) and saved_token_can_reconnect(credentials, token)
            except Exception:
                ready = False
            if ready:
                self.reconnect_last_account()

    def reconnect_last_account(self) -> None:
        saved = load_last_account(self._settings_cache_path())
        if not saved:
            self.open_connect_dialog()
            return
        mode = str(saved.get("mode") or "")
        folder = FolderId.SPAM if str(saved.get("folder") or "").upper() in {"SPAM", "SPAM"} or saved.get("folder") == "Spam" else FolderId.INBOX
        if str(saved.get("folder") or "") == "Spam":
            folder = FolderId.SPAM
        payload = {
            "mode": mode or "Demo Mode",
            "folder": folder,
            "username": saved.get("username") or "",
            "email": saved.get("username") or "",
            "host": saved.get("host") or "",
            "port": int(saved.get("port") or 993),
            "security": saved.get("security") or "ssl",
            "spam_folder": saved.get("spam_folder") or "",
            "trash_folder": saved.get("trash_folder") or "",
            "credentials": saved.get("credentials") or "",
            "preset": saved.get("preset") or "",
            "password": "",
        }
        if mode.startswith("IMAP"):
            account_key = str(saved.get("account_key") or "")
            password = load_imap_password(account_key) if account_key else ""
            if not password:
                self.open_connect_dialog()
                return
            payload["password"] = password
        self._connect_with_payload(payload)

    def open_connect_dialog(self) -> None:
        saved = load_last_account(self._settings_cache_path())
        dialog = ConnectionDialog(
            self.root, initial_folder=self._current_folder(), initial=saved
        )
        self.root.wait_window(dialog)
        if getattr(dialog, "forgot", False):
            saved_now = load_last_account(self._settings_cache_path()) or saved or {}
            forget_imap_password(str(saved_now.get("account_key") or ""))
            forget_last_account(self._settings_cache_path())
            self.controller.offline_account_key = ""
            self.controller.offline_account_label = ""
            if not self.controller.backend:
                self._clear_panes()
            messagebox.showinfo(
                "Saved account forgotten",
                "The last account details were removed from this computer. "
                "Connect again when you want to save a new default.",
                parent=self.root,
            )
            return
        if not dialog.result:
            return
        self._connect_with_payload(dialog.result)

    def _connect_with_payload(self, payload: dict) -> None:
        self.folder_var.set(payload["folder"].label)
        self.controller.folder = payload["folder"]

        def work() -> None:
            mode = payload["mode"]
            password = payload.get("password") or ""
            if mode.startswith("Demo"):
                backend = DemoBackend()
            elif mode.startswith("IMAP"):
                backend = ImapBackend(
                    username=payload["username"],
                    password=password,
                    host=payload["host"],
                    port=payload["port"],
                    security=payload["security"],
                    spam_folder=payload.get("spam_folder") or None,
                    trash_folder=payload.get("trash_folder") or None,
                )
                payload["password"] = ""
            else:
                if not oauth_packages_available():
                    raise MissingOAuthDependencies(
                        "Gmail (Google sign-in) needs optional packages.\n\n"
                        "Demo Mode and IMAP still work.\n\n"
                        "Install with:\n    pip install -r requirements-oauth.txt\n\n"
                        "Then follow docs/GMAIL_OAUTH_SETUP.md."
                    )
                backend = GmailImapOAuthBackend(credentials_path=payload["credentials"])
            self.controller.connect(backend)
            self.controller.offline_account_key = backend.account_key()
            self.controller.offline_account_label = backend.account_label()
            save_last_account(
                {
                    "mode": mode,
                    "folder": payload["folder"].label,
                    "host": payload.get("host") or "",
                    "port": payload.get("port") or 993,
                    "security": payload.get("security") or "ssl",
                    "username": (
                        payload.get("username")
                        or payload.get("email")
                        or getattr(backend, "username", "")
                        or backend.account_label()
                    ),
                    "credentials": payload.get("credentials") or "",
                    "spam_folder": payload.get("spam_folder") or "",
                    "trash_folder": payload.get("trash_folder") or "",
                    "preset": payload.get("preset") or "",
                    "account_key": backend.account_key(),
                    "account_label": backend.account_label(),
                },
                cache_path=self._settings_cache_path(),
            )
            if mode.startswith("IMAP") and password:
                store_imap_password(backend.account_key(), password)
            # Instant cached view is marshaled after connect; then fetch a first page
            # only when this folder has no indexed headers yet.
            if self.controller.indexed_count() == 0:
                self.controller.load_page(
                    resume=False,
                    progress=self._progress,
                    cancelled=self._cancel.is_set,
                    on_saved=self._request_refresh,
                )
            self._request_refresh()

        self._progress_mode = "load"
        self._run_background(work, "Connected")

    def _clear_message_pane(self) -> None:
        for item in self.message_tree.get_children():
            self.message_tree.delete(item)

    def _clear_panes(self) -> None:
        self._suppress_sender_select = True
        try:
            for item in self.sender_tree.get_children():
                self.sender_tree.delete(item)
            self._clear_message_pane()
            self._painted_selection = ()
            self._painted_folder = None
            self._painted_account = ""
        finally:
            self._suppress_sender_select = False

    def _displayed_list_matches_folder(self) -> bool:
        return (
            self._painted_folder == self.controller.folder
            and (self._painted_account or "") == (self.controller.account_key or "")
        )

    def _on_folder_changed(self) -> None:
        if self._busy:
            self.folder_var.set(self.controller.folder.label)
            return
        self.controller.folder = self._current_folder()
        self._kept_ids.clear()
        self._begin_view_generation()
        self._clear_panes()
        self._start_background_view_refresh(interactive=True)
        if self.controller.backend and self.controller.indexed_count() == 0:
            self.load_more()

    def apply_header_limit(self) -> bool:
        """Validate the Headers box and store the count. Does not start a download."""
        raw = (self.page_size_var.get() or "").strip()
        try:
            value = int(raw)
        except ValueError:
            messagebox.showerror(
                "Invalid header count",
                "Enter a positive whole number of headers, for example 1000.",
                parent=self.root,
            )
            return False
        if value <= 0:
            messagebox.showerror(
                "Invalid header count",
                "Enter a positive whole number of headers, for example 1000.",
                parent=self.root,
            )
            return False
        self.controller.page_size = value
        self.page_size_var.set(str(value))
        # Keep the confirmation visible; do not kick off Refresh or Load More.
        self.status_var.set(f"Header limit set to {value}. Click Refresh to load.")
        self.progress_var.set("")
        return True

    def _on_sort_changed(self) -> None:
        self.controller.sort_key = self._sort_key_from_label()
        self._start_background_view_refresh(interactive=True)

    def refresh_new_mail(self) -> None:
        """Load up to ``controller.page_size`` headers for the current folder."""
        if not self.controller.backend:
            messagebox.showinfo("Not connected", "Connect to a mailbox first.", parent=self.root)
            return

        def work() -> None:
            # First load uses the configured header count. Later Refresh calls
            # still fetch a page of that size: new mail if the index is complete,
            # otherwise the next older window.
            saved = self._request_refresh
            if self.controller.indexed_count() == 0:
                self.controller.load_page(
                    resume=False, progress=self._progress, cancelled=self._cancel.is_set, on_saved=saved
                )
            else:
                state = self.controller.sync_state()
                if state and state.complete:
                    self.controller.load_page(
                        refresh_new=True,
                        progress=self._progress,
                        cancelled=self._cancel.is_set,
                        on_saved=saved,
                    )
                else:
                    self.controller.load_page(
                        resume=True,
                        progress=self._progress,
                        cancelled=self._cancel.is_set,
                        on_saved=saved,
                    )
                # Reconcile only after the folder is fully indexed, and keep
                # the budget short so repeated Refresh clicks stay responsive.
                state = self.controller.sync_state()
                if state and state.complete:
                    self.controller.reconcile_missing_messages(
                        cancelled=self._cancel.is_set,
                        progress=self._progress,
                        time_budget_s=1.0,
                    )

        self._progress_mode = "load"
        self._run_background(work, "Refreshed")

    def load_more(self) -> None:
        if not self.controller.backend:
            messagebox.showinfo("Not connected", "Connect to a mailbox first.", parent=self.root)
            return

        def work() -> None:
            self.controller.load_page(
                resume=True,
                progress=self._progress,
                cancelled=self._cancel.is_set,
                on_saved=self._request_refresh,
            )

        self._progress_mode = "load"
        self._run_background(work, "Page loaded")

    def preload_index(self) -> None:
        if not self.controller.backend:
            messagebox.showinfo("Not connected", "Connect to a mailbox first.", parent=self.root)
            return

        def work() -> None:
            self.controller.preload_until_complete(
                progress=self._progress,
                cancelled=self._cancel.is_set,
                on_saved=self._request_refresh,
            )

        self._progress_mode = "preload"
        self._run_background(work, "Pre-load finished")

    def search_sender_on_server(self) -> None:
        """Search the mail server for a sender that may not be cached yet."""
        if not self.controller.backend:
            messagebox.showinfo("Not connected", "Connect to a mailbox first.", parent=self.root)
            return
        query = (self.server_search_var.get() or "").strip()
        if not query:
            messagebox.showinfo(
                "Find sender",
                "Type a sender address or name, then click Search server.",
                parent=self.root,
            )
            return
        folder = self.controller.folder
        backend = self.controller.backend

        def work() -> None:
            found = self.controller.search_sender_on_server(
                query,
                progress=self._progress,
                cancelled=self._cancel.is_set,
                on_saved=self._request_refresh,
                folder=folder,
                backend=backend,
            )
            if self._cancel.is_set():
                self._ui_queue.put(("info", f"Search stopped. Loaded {found} matching header(s) so far."))
            elif found == 0:
                self._ui_queue.put(("info", f"No messages from “{query}” were found in {folder.label}."))
            else:
                # Show the matching senders in the local Quick Filter after the cache write.
                self.root.after(0, lambda: self.search_var.set(query))

        self._progress_mode = "load"
        self._run_background(work, "Sender search finished")

    # --------------------------------------------------------------- views
    def refresh_views(self) -> None:
        """Paint the current cache. Interactive UI paths use the background refresh."""
        snapshot = self._view_snapshot()
        snapshot["generation"] = self._begin_view_generation()
        # Keep controller fields in sync for later selection/status actions.
        self.controller.query = snapshot["query"]
        self.controller.message_keyword = snapshot.get("message_keyword") or ""
        self.controller.sort_key = snapshot["sort_key"]
        model = self._compute_view_model(snapshot)
        self._apply_view_model(model, background=False)

    def _selected_sender_emails(self) -> list[str]:
        selected = list(self.sender_tree.selection())
        if not selected or ALL_SENDERS_IID in selected:
            return []
        return [iid for iid in selected if iid != ALL_SENDERS_IID]

    def _paint_messages(self, messages) -> None:
        for item in self.message_tree.get_children():
            self.message_tree.delete(item)
        for index, message in enumerate(messages):
            tag = "even" if index % 2 else "odd"
            from_label = (
                f"{message.display_name} <{message.sender_email}>"
                if message.display_name
                else message.sender_email
            )
            keep_mark = "☑" if message.msg_id in self._kept_ids else "☐"
            self.message_tree.insert(
                "",
                "end",
                iid=message.msg_id,
                values=(
                    keep_mark,
                    message.subject,
                    from_label,
                    format_display_date(message.date),
                    format_message_size(message.size_bytes),
                ),
                tags=(tag,),
            )

    def _on_message_click(self, event) -> Optional[str]:
        if self.message_tree.identify("region", event.x, event.y) != "cell":
            return None
        if self.message_tree.identify_column(event.x) != "#1":
            return None
        row = self.message_tree.identify_row(event.y)
        if not row:
            return None
        self._toggle_keep(row)
        return "break"

    def _toggle_keep(self, msg_id: str) -> None:
        if msg_id in self._kept_ids:
            self._kept_ids.discard(msg_id)
            mark = "☐"
        else:
            self._kept_ids.add(msg_id)
            mark = "☑"
        if self.message_tree.exists(msg_id):
            values = list(self.message_tree.item(msg_id, "values"))
            if values:
                values[0] = mark
                self.message_tree.item(msg_id, values=values)

    def select_all_keep(self) -> None:
        for msg_id in self.message_tree.get_children():
            self._kept_ids.add(msg_id)
            values = list(self.message_tree.item(msg_id, "values"))
            if values:
                values[0] = "☑"
                self.message_tree.item(msg_id, values=values)

    def deselect_all_keep(self) -> None:
        for msg_id in self.message_tree.get_children():
            self._kept_ids.discard(msg_id)
            values = list(self.message_tree.item(msg_id, "values"))
            if values:
                values[0] = "☐"
                self.message_tree.item(msg_id, values=values)

    def _reload_messages(self) -> None:
        self._start_background_view_refresh(interactive=True, selection_only=True)

    def _on_sender_selected(self) -> None:
        current = tuple(self.sender_tree.selection())
        if self._suppress_sender_select or current == self._painted_selection:
            # Tk delivers <<TreeviewSelect>> after paint. Ignore the echo from
            # restoring the same selection.
            return
        self._painted_selection = current
        self._start_background_view_refresh(interactive=True, selection_only=True)

    def _on_message_selected(self) -> None:
        selection = self.message_tree.selection()
        if not selection:
            return
        msg_id = selection[0]
        self._selected_message_id = msg_id
        values = self.message_tree.item(msg_id, "values")
        _keep, subject, from_label, date_label, size_label = values
        self.preview_subject.configure(text=subject or "(no subject)")
        self.preview_from.configure(text=f"From: {from_label}")
        self.preview_date.configure(text=f"Date: {date_label}")
        self.preview_size.configure(text=f"Size: {size_label}")
        folder = self.controller.folder
        account = self.controller.account_key
        backend = self.controller.backend
        state = self.controller.cache.get_sync_state(account, folder.value) if account else None
        uidvalidity = state.uidvalidity if state else ""
        cache_key = (account, folder.value, uidvalidity, msg_id)
        cached = self._body_cache.get(cache_key)
        if cached is not None:
            self._set_preview_body(cached)
            return
        busy = bool(getattr(backend, "connection_busy", lambda: False)())
        self._set_preview_body(
            "Waiting for the mailbox connection…" if busy else "Loading message…"
        )

        def work() -> None:
            try:
                body = self.controller.get_message_body(msg_id, folder=folder, backend=backend)
            except Exception as exc:
                body = f"Could not load this message. {exc}"
                self._ui_queue.put(("preview", (cache_key, msg_id, body)))
                return
            self._body_cache[cache_key] = body
            self._ui_queue.put(("preview", (cache_key, msg_id, body)))

        threading.Thread(target=work, daemon=True).start()

    def _apply_loaded_body(self, cache_key, msg_id: str, body: str) -> None:
        folder = self.controller.folder
        account = self.controller.account_key
        if cache_key[0] != account or cache_key[1] != folder.value:
            return
        if self._selected_message_id == msg_id:
            self._set_preview_body(body or "(empty message)")

    def _set_preview_body(self, text: str) -> None:
        self.preview_text.configure(state="normal")
        self.preview_text.delete("1.0", "end")
        self.preview_text.insert("1.0", text)
        self.preview_text.configure(state="disabled")

    def _sort_senders_by_column(self, column: str) -> None:
        mapping = {
            "count": "Highest email count",
            "size": "Largest size (MB)",
            "date": "Most recent date",
            "email": "Sender name (A–Z)",
            "name": "Sender name (A–Z)",
        }
        self.sort_var.set(mapping.get(column, "Highest email count"))
        self._on_sort_changed()

    def _sort_messages_by_column(self, column: str) -> None:
        if column == "keep":
            return
        if self.controller.message_sort_column == column:
            self.controller.message_sort_desc = not self.controller.message_sort_desc
        else:
            self.controller.message_sort_column = column
            self.controller.message_sort_desc = column in {"date", "size"}
        self._reload_messages()

    # -------------------------------------------------------------- delete
    def delete_selected(self) -> None:
        if not self.controller.backend:
            messagebox.showinfo("Not connected", "Connect to a mailbox first.", parent=self.root)
            return
        if not self._displayed_list_matches_folder():
            messagebox.showinfo(
                "Folder changed",
                "Wait until the sender list for the current folder has finished loading, then delete.",
                parent=self.root,
            )
            return
        senders = self._selected_sender_emails()
        if not senders:
            messagebox.showinfo(
                "Select senders",
                "Select one or more senders in the left pane. All Senders cannot be deleted in one step.",
                parent=self.root,
            )
            return
        if any(is_untrustworthy_address(sender) for sender in senders):
            messagebox.showinfo(
                "Sender address unavailable",
                "One selected sender address could not be read reliably, so nothing will be deleted. "
                "Quoted local parts that contain spaces or commas are also treated as unknown.",
                parent=self.root,
            )
            return
        mode = self._current_delete_mode()
        folder = self.controller.folder
        backend = self.controller.backend
        account = self.controller.account_key
        loaded_ids = self.controller.cache.message_ids_for_senders(account, folder.value, senders)
        keep_ids = [msg_id for msg_id in loaded_ids if msg_id in self._kept_ids]
        delete_loaded_ids = [msg_id for msg_id in loaded_ids if msg_id not in self._kept_ids]
        loaded_bytes = self.controller.cache.total_size_bytes(
            account, folder.value, msg_ids=delete_loaded_ids
        )
        keep_bytes = self.controller.cache.total_size_bytes(account, folder.value, msg_ids=keep_ids)
        dialog = DeleteConfirmDialog(
            self.root,
            senders=senders,
            loaded_count=len(delete_loaded_ids),
            loaded_bytes=loaded_bytes,
            folder_label=folder.label,
            mode=mode,
            keep_count=len(keep_ids),
            keep_bytes=keep_bytes,
        )
        self.root.wait_window(dialog)
        if dialog.result is None:
            return
        scope = dialog.result

        def work() -> None:
            resolved = self.controller.resolve_delete_ids(
                senders,
                scope,
                progress=self._progress,
                cancelled=self._cancel.is_set,
                folder=folder,
                backend=backend,
            )
            keep_now = set(keep_ids)
            ids = [msg_id for msg_id in resolved.ids if msg_id not in keep_now]
            resolved.ids = ids
            size_bytes, size_unknown = self.controller.ensure_headers_cached(
                ids,
                folder=resolved.folder,
                backend=resolved.backend,
                cancelled=self._cancel.is_set,
                progress=self._progress,
            )
            # Server-side search may find messages that are not cached yet.
            confirmed = {"ok": False}
            done = threading.Event()

            def ask() -> None:
                confirmed["ok"] = confirm_exact_delete(
                    self.root,
                    senders,
                    len(ids),
                    size_bytes,
                    mode,
                    resolved.folder.label,
                    keep_count=len(keep_now),
                    size_unknown=size_unknown,
                )
                done.set()

            self.root.after(0, ask)
            done.wait()
            if not confirmed["ok"] or not ids:
                return
            result = self.controller.delete_messages(
                resolved,
                mode,
                progress=self._progress,
                cancelled=self._cancel.is_set,
                keep_ids=keep_now,
            )
            for msg_id in result.deleted_ids:
                self._kept_ids.discard(msg_id)
            summary = (
                f"Deleted {result.deleted} of {result.requested} email(s) "
                f"({format_size_mb(result.freed_bytes)})."
            )
            if result.errors:
                summary += "\n\nErrors:\n" + "\n".join(result.errors)
            self._ui_queue.put(("info", summary))

        self._progress_mode = "delete"
        self._run_background(work, "Deletion finished")

    def _on_close(self) -> None:
        self._cancel.set()
        self._hide_progress_bar()
        backend = self.controller.backend
        self.controller.backend = None
        self.root.destroy()

        def closer() -> None:
            if backend is not None:
                try:
                    backend.disconnect()
                except Exception:
                    pass

        threading.Thread(target=closer, daemon=True).start()


def launch_app() -> None:
    root = tk.Tk()
    SpamCleanerApp(root)
    root.mainloop()


def instantiate_for_smoke(withdraw: bool = True) -> tuple[tk.Tk, SpamCleanerApp]:
    """Headless-safe helper used by tests."""
    root = tk.Tk()
    if withdraw:
        root.withdraw()
    app = SpamCleanerApp(root)
    root.update_idletasks()
    return root, app
