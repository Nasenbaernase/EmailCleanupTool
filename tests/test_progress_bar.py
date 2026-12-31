"""Graphical progress bar mapping and Tk-thread updates."""

from __future__ import annotations

import threading
import time

from email_cleanup_tool.backends.demo import DemoBackend
from email_cleanup_tool.controller import SpamCleanerController
from email_cleanup_tool.models import DeleteMode, DeleteScope, FolderId
from email_cleanup_tool.ui.app import (
    SpamCleanerApp,
    bar_counts_from_progress,
    progress_bar_percent,
)
from tests.test_gui_layout import _tk_or_skip


def _pump(root, seconds: float = 1.5, done=None) -> None:
    deadline = time.time() + seconds
    while time.time() < deadline:
        root.update()
        if done and done():
            return
        time.sleep(0.01)


def test_progress_bar_percent_needs_a_positive_total():
    assert progress_bar_percent(25, 100) == 25.0
    assert progress_bar_percent(0, 500000) == 0.0
    assert progress_bar_percent(600, 500) == 100.0
    assert progress_bar_percent(10, None) is None
    assert progress_bar_percent(10, 0) is None


def test_preload_bar_uses_indexed_count_against_folder_total():
    # IMAP reports page-local current and folder EXISTS as total.
    current, total = bar_counts_from_progress(
        "Loaded 400 / 1000...",
        400,
        500000,
        mode="preload",
        indexed=2400,
        folder_total=500000,
    )
    assert (current, total) == (2400, 500000)


def test_preload_bar_falls_back_to_reported_total_when_estimate_missing():
    current, total = bar_counts_from_progress(
        "Loaded 10 / 38...",
        10,
        38,
        mode="preload",
        indexed=10,
        folder_total=None,
    )
    assert (current, total) == (10, 38)


def test_preload_bar_is_indeterminate_without_a_folder_total():
    current, total = bar_counts_from_progress(
        "Working…",
        0,
        None,
        mode="preload",
        indexed=12,
        folder_total=None,
    )
    assert current == 12
    assert total is None
    assert progress_bar_percent(current, total) is None


def test_refresh_bar_uses_loaded_page_counts_not_imap_folder_exists():
    current, total = bar_counts_from_progress(
        "Loaded 400 / 1000...",
        400,
        500000,
        mode="load",
    )
    assert (current, total) == (400, 1000)


def test_delete_bar_uses_deleted_counts():
    current, total = bar_counts_from_progress(
        "Deleted 7 / 20...",
        7,
        20,
        mode="delete",
    )
    assert (current, total) == (7, 20)


def test_progress_bar_starts_hidden_and_shows_while_busy(cache_path):
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    app = SpamCleanerApp(root, controller=controller)
    root.update_idletasks()
    assert app.progress_bar.winfo_class() == "TProgressbar"
    assert app._progress_bar_shown is False

    app._busy = True
    app._show_progress_bar(indeterminate=True)
    root.update_idletasks()
    assert app._progress_bar_shown is True
    assert app._progress_bar_frame.winfo_manager() == "pack"
    slaves = list(root.pack_slaves())
    assert slaves.index(app._progress_bar_frame) < slaves.index(app._panes)
    assert str(app.progress_bar.cget("mode")) == "indeterminate"

    app._ui_queue.put(("progress", {"text": "Loaded 40 / 80...", "current": 40, "total": 80}))
    app._poll_queue()
    assert app.progress_var.get() == "Loaded 40 / 80..."
    assert str(app.progress_bar.cget("mode")) == "determinate"
    assert float(app.progress_bar.cget("value")) == 50.0

    app._ui_queue.put(("done", "Pre-load finished"))
    app._poll_queue()
    _pump(root, 1.0, done=lambda: not app._busy)
    assert app._busy is False
    assert app._progress_bar_shown is False
    assert float(app.progress_bar.cget("value")) == 0.0
    root.destroy()
    controller.close()


def test_progress_bar_hides_after_error_and_stays_during_stop(cache_path, monkeypatch):
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    app = SpamCleanerApp(root, controller=controller)
    monkeypatch.setattr(
        "email_cleanup_tool.ui.app.messagebox.showerror",
        lambda *args, **kwargs: None,
    )
    app._busy = True
    app._show_progress_bar(indeterminate=True)
    app.cancel_work()
    assert app.progress_var.get() == "Stopping…"
    assert app._progress_bar_shown is True

    app._ui_queue.put(("error", "boom"))
    app._poll_queue()
    _pump(root, 1.0, done=lambda: not app._busy)
    assert app._busy is False
    assert app._progress_bar_shown is False
    root.destroy()
    controller.close()


def test_string_progress_payload_still_updates_status_text(cache_path):
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    app = SpamCleanerApp(root, controller=controller)
    app._ui_queue.put(("progress", "Loaded 400 / 500000..."))
    app._poll_queue()
    assert app.progress_var.get() == "Loaded 400 / 500000..."
    root.destroy()
    controller.close()


def test_progress_callback_posts_bar_counts_without_touching_tk(cache_path):
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    app = SpamCleanerApp(root, controller=controller)
    app._busy = True
    app._progress_mode = "delete"
    seen: list[object] = []

    def worker() -> None:
        app._progress("Deleted 3 / 9...", 3, 9)
        seen.append(True)

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join(timeout=2)
    assert seen == [True]
    kind, payload = app._ui_queue.get_nowait()
    assert kind == "progress"
    assert payload["current"] == 3
    assert payload["total"] == 9
    app._ui_queue.put((kind, payload))
    app._poll_queue()
    assert float(app.progress_bar.cget("value")) == 100.0 * 3 / 9
    root.destroy()
    controller.close()


def test_preload_progress_callback_uses_cache_counts(cache_path):
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    controller.folder = FolderId.SPAM
    controller.connect(DemoBackend())
    controller.page_size = 10
    controller.load_page(resume=False)
    indexed = controller.indexed_count()
    assert indexed == 10
    app = SpamCleanerApp(root, controller=controller)
    app._busy = True
    app._progress_mode = "preload"
    app._progress("Loaded 10 / 10...", 10, 10)
    kind, payload = app._ui_queue.get_nowait()
    assert kind == "progress"
    folder_total = controller.sync_state().estimated_total
    assert payload["current"] == indexed
    assert payload["total"] == folder_total
    root.destroy()
    controller.close()


def test_demo_preload_shows_and_moves_the_progress_bar(cache_path):
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    controller.folder = FolderId.SPAM
    controller.page_size = 8
    app = SpamCleanerApp(root, controller=controller)
    app.folder_var.set("Spam")
    controller.connect(DemoBackend())

    original = app._progress

    def slow_progress(message: str, current: int, total):
        original(message, current, total)
        time.sleep(0.02)

    app._progress = slow_progress  # type: ignore[method-assign]
    seen_shown = False
    seen_values: list[float] = []
    app.preload_index()
    deadline = time.time() + 4.0
    while time.time() < deadline:
        root.update()
        if app._progress_bar_shown:
            seen_shown = True
            if str(app.progress_bar.cget("mode")) == "determinate":
                seen_values.append(float(app.progress_bar.cget("value")))
        if not app._busy and seen_shown:
            break
        time.sleep(0.01)

    assert seen_shown
    assert seen_values
    assert max(seen_values) > min(seen_values) or max(seen_values) > 0
    assert app._busy is False
    assert app._progress_bar_shown is False
    assert controller.indexed_count() >= 25
    root.destroy()
    controller.close()


def test_demo_delete_moves_the_progress_bar(cache_path):
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    controller.folder = FolderId.SPAM
    backend = DemoBackend()
    controller.connect(backend)
    controller.preload_until_complete()
    app = SpamCleanerApp(root, controller=controller)
    app.folder_var.set("Spam")
    app.refresh_views()
    app._painted_folder = FolderId.SPAM
    app._painted_account = controller.account_key

    seen_values: list[float] = []
    original = app._progress

    def capture(message: str, current: int, total):
        original(message, current, total)
        time.sleep(0.02)

    app._progress = capture  # type: ignore[method-assign]
    ids = controller.loaded_ids_for_senders(["promo@deals-blast.example"])
    assert ids

    def work() -> None:
        resolved = controller.resolve_delete_ids(
            ["promo@deals-blast.example"],
            DeleteScope.LOADED,
            progress=app._progress,
            cancelled=app._cancel.is_set,
        )
        controller.delete_messages(
            resolved,
            DeleteMode.TRASH,
            progress=app._progress,
            cancelled=app._cancel.is_set,
        )

    app._progress_mode = "delete"
    app._run_background(work, "Deletion finished")
    deadline = time.time() + 4.0
    while time.time() < deadline:
        root.update()
        if app._progress_bar_shown and str(app.progress_bar.cget("mode")) == "determinate":
            seen_values.append(float(app.progress_bar.cget("value")))
        if not app._busy:
            break
        time.sleep(0.01)

    assert seen_values
    assert max(seen_values) > 0
    assert app._progress_bar_shown is False
    leftover = [
        message
        for message in backend.fetch_page(FolderId.SPAM, page_size=500).messages
        if message.sender_email == "promo@deals-blast.example"
    ]
    assert leftover == []
    root.destroy()
    controller.close()
