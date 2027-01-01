"""Sender-list refresh coalescing and large-cache view queries."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

from email_cleanup_tool.controller import SpamCleanerController
from email_cleanup_tool.models import FolderId, SpamMessage
from email_cleanup_tool.ui.app import VIEW_REFRESH_MIN_INTERVAL_S, SpamCleanerApp
from tests.test_gui_layout import _tk_or_skip


class _FakeBackend:
    name = "Fake"

    def account_key(self) -> str:
        return "imap:imap.gmail.com:user@example.com"

    def is_connected(self) -> bool:
        return True

    def account_label(self) -> str:
        return "user@example.com"

    def disconnect(self) -> None:
        return None


def _msg(i: int, senders: int) -> SpamMessage:
    sender = i % senders
    return SpamMessage(
        msg_id=str(i + 1),
        sender_email=f"sender{sender:05d}@example.com",
        display_name=f"Sender {sender}",
        subject=f"Subject {i} unique-token",
        date=datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(minutes=i),
        size_bytes=1000 + (i % 50),
    )


def _fill(controller: SpamCleanerController, count: int, senders: int) -> None:
    controller.backend = _FakeBackend()
    controller.folder = FolderId.INBOX
    batch: list[SpamMessage] = []
    for i in range(count):
        batch.append(_msg(i, senders))
        if len(batch) == 400:
            controller.cache.upsert_messages(controller.account_key, "INBOX", batch)
            batch = []
    if batch:
        controller.cache.upsert_messages(controller.account_key, "INBOX", batch)


def test_cached_messages_limit_and_sender_selection(controller):
    _fill(controller, 2500, 25)
    newest = controller.cached_messages()
    assert len(newest) == 2000
    assert newest[0].timestamp >= newest[-1].timestamp
    selected = controller.cached_messages(["sender00000@example.com"])
    assert selected
    assert all(item.sender_email == "sender00000@example.com" for item in selected)
    assert selected[0].timestamp >= selected[-1].timestamp


def test_quick_filter_still_matches_subject_after_skipping_idle_subject_scan(controller):
    _fill(controller, 40, 8)
    controller.query = "unique-token"
    groups = controller.cached_sender_groups()
    assert len(groups) == 8
    controller.query = "sender00003"
    groups = controller.cached_sender_groups()
    assert [group.email for group in groups] == ["sender00003@example.com"]


def test_poll_queue_coalesces_chunk_refreshes_and_keeps_progress(cache_path):
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    app = SpamCleanerApp(root, controller=controller)
    calls: list[int] = []
    original = app.refresh_views

    def spy() -> None:
        calls.append(1)
        original()

    app.refresh_views = spy  # type: ignore[method-assign]
    app._ui_queue.put(("progress", "Loaded 400 / 500000..."))
    for _ in range(30):
        app._request_refresh()
    app._poll_queue()
    _pump(root, 1.5, done=lambda: not app._view_refresh_running)
    assert app.progress_var.get() == "Loaded 400 / 500000..."
    assert calls == []
    root.destroy()
    controller.close()


def test_refresh_interval_grows_with_last_refresh_duration(cache_path):
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    app = SpamCleanerApp(root, controller=controller)
    app._last_refresh_duration = 1.4
    assert app._refresh_interval() >= 2.8
    app._busy = True
    app._last_view_refresh = time.monotonic()
    calls: list[int] = []
    app.refresh_views = lambda: calls.append(1)  # type: ignore[method-assign]
    app._request_refresh()
    app._poll_queue()
    assert calls == []
    assert app._view_refresh_pending is True
    root.destroy()
    controller.close()


def test_search_trace_is_debounced(cache_path):
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    app = SpamCleanerApp(root, controller=controller)
    calls: list[int] = []
    original = app.refresh_views

    def spy() -> None:
        calls.append(1)
        original()

    started: list[int] = []
    original_start = app._start_background_view_refresh

    def start_spy(*, interactive: bool = False, selection_only: bool = False) -> None:
        started.append(1)
        original_start(interactive=interactive, selection_only=selection_only)

    app._start_background_view_refresh = start_spy  # type: ignore[method-assign]
    app.search_var.set("s")
    app.search_var.set("se")
    app.search_var.set("sender")
    assert started == []
    root.update()
    deadline = time.time() + 1.0
    while time.time() < deadline and not started:
        root.update()
        time.sleep(0.02)
    assert started
    root.destroy()
    controller.close()


def test_sender_groups_are_reused_until_cache_changes(controller):
    _fill(controller, 80, 8)
    calls = {"n": 0}
    original = controller.cache.list_senders

    def spy(account_key, folder):
        calls["n"] += 1
        return original(account_key, folder)

    controller.cache.list_senders = spy  # type: ignore[method-assign]
    first = controller.cached_sender_groups()
    second = controller.cached_sender_groups()
    assert [g.email for g in first] == [g.email for g in second]
    assert calls["n"] == 1
    controller.cache.upsert_messages(
        controller.account_key,
        "INBOX",
        [_msg(1000, 8)],
    )
    controller.cached_sender_groups()
    assert calls["n"] == 2


def test_filtered_messages_do_not_need_the_whole_folder(controller):
    _fill(controller, 2500, 25)
    controller.query = "sender00003"
    messages = controller.cached_messages()
    assert messages
    assert all("sender00003" in item.sender_email or "sender00003" in item.subject for item in messages)
    assert len(messages) <= 2000


def test_throttled_refresh_still_paints_final_state(cache_path):
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    app = SpamCleanerApp(root, controller=controller)
    calls: list[str] = []
    original = app.refresh_views

    def spy() -> None:
        calls.append("refresh")
        original()

    app.refresh_views = spy  # type: ignore[method-assign]
    app._busy = True
    app._last_view_refresh = time.monotonic()
    app._request_refresh()
    app._poll_queue()
    assert calls == []
    assert app._view_refresh_pending is True

    app._ui_queue.put(("done", "Pre-load finished"))
    app._poll_queue()
    _pump(root, 1.5, done=lambda: not app._view_refresh_running and not app._busy)
    assert app._busy is False
    assert app.progress_var.get() == "Pre-load finished"
    assert app._view_refresh_pending is False
    assert VIEW_REFRESH_MIN_INTERVAL_S > 0
    root.destroy()
    controller.close()


def test_sender_selection_reloads_only_that_sender(cache_path):
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    _fill(controller, 120, 6)
    app = SpamCleanerApp(root, controller=controller)
    app.refresh_views()
    app.sender_tree.selection_set("sender00002@example.com")
    app._on_sender_selected()
    _pump(root, 1.5, done=lambda: bool(app.message_tree.get_children()) and not app._view_refresh_running)
    rows = app.message_tree.get_children()
    assert rows
    for iid in rows:
        from_label = app.message_tree.item(iid, "values")[2]
        assert "sender00002@example.com" in from_label
    root.destroy()
    controller.close()


def test_stale_background_view_does_not_restore_old_selection(cache_path):
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    _fill(controller, 40, 4)
    app = SpamCleanerApp(root, controller=controller)
    app.refresh_views()
    app.sender_tree.selection_set("sender00001@example.com")
    app._on_sender_selected()
    stale = app._compute_view_model({**app._view_snapshot(), "generation": app._view_generation})
    app.sender_tree.selection_set("sender00002@example.com")
    app._on_sender_selected()
    app.refresh_views()
    app._ui_queue.put(("views", stale))
    app._poll_queue()
    assert app.sender_tree.selection() == ("sender00002@example.com",)
    root.destroy()
    controller.close()


def test_sync_refresh_does_not_clear_running_background_flag(cache_path):
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    app = SpamCleanerApp(root, controller=controller)
    app._view_refresh_running = True
    app.refresh_views()
    assert app._view_refresh_running is True
    root.destroy()
    controller.close()


def test_background_compute_does_not_mutate_controller_query(controller):
    _fill(controller, 20, 4)
    controller.query = "keep-me"
    controller.sort_key = controller.sort_key
    from email_cleanup_tool.ui.app import SpamCleanerApp
    import tkinter as tk

    try:
        root = tk.Tk()
        root.withdraw()
    except tk.TclError:
        return
    app = SpamCleanerApp(root, controller=controller)
    snapshot = app._view_snapshot()
    snapshot["query"] = "sender00001"
    snapshot["generation"] = 1
    app._compute_view_model(snapshot)
    assert controller.query == "keep-me"
    root.destroy()


def test_filtered_out_sender_falls_back_to_all_senders(cache_path):
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    _fill(controller, 40, 4)
    app = SpamCleanerApp(root, controller=controller)
    app.refresh_views()
    app.sender_tree.selection_set("sender00001@example.com")
    app._on_sender_selected()
    app.search_var.set("sender00002")
    app.refresh_views()
    assert app.sender_tree.selection() == ("__all_senders__",) or "sender00002@example.com" in app.sender_tree.selection()
    selected = app._selected_sender_emails()
    messages = app.message_tree.get_children()
    if not selected:
        assert "Selected" not in app.status_var.get()
    else:
        assert selected == ["sender00002@example.com"]
    assert messages
    root.destroy()
    controller.close()


def test_apply_view_model_does_not_mark_pending_just_because_busy(cache_path):
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    _fill(controller, 12, 3)
    app = SpamCleanerApp(root, controller=controller)
    app.refresh_views()
    app._busy = True
    app._view_refresh_pending = False
    snapshot = app._view_snapshot()
    snapshot["generation"] = app._begin_view_generation()
    model = app._compute_view_model(snapshot)
    app._apply_view_model(model, background=True)
    assert app._view_refresh_pending is False
    root.destroy()
    controller.close()


def _pump(root, seconds: float = 1.0, done=None) -> None:
    deadline = time.time() + seconds
    while time.time() < deadline:
        root.update()
        if done and done():
            return
        time.sleep(0.01)


def test_repaint_selection_echo_does_not_bump_generation(cache_path):
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    _fill(controller, 20, 4)
    app = SpamCleanerApp(root, controller=controller)
    app.refresh_views()
    app.sender_tree.selection_set("sender00001@example.com")
    app._on_sender_selected()
    generation = app._view_generation
    app.refresh_views()
    _pump(root, 0.3)
    assert app._view_generation == generation + 1
    assert app.sender_tree.selection() == ("sender00001@example.com",)
    root.destroy()
    controller.close()


def test_selecting_sender_during_background_filter_keeps_search(cache_path):
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    _fill(controller, 40, 4)
    app = SpamCleanerApp(root, controller=controller)
    app.refresh_views()
    original = controller.cached_sender_groups

    def slow_groups(*args, **kwargs):
        time.sleep(0.25)
        return original(*args, **kwargs)

    controller.cached_sender_groups = slow_groups  # type: ignore[method-assign]
    app.search_var.set("sender00002")
    app._start_interactive_view_refresh()
    app.sender_tree.selection_set("sender00002@example.com")
    app._on_sender_selected()
    _pump(root, 2.0, done=lambda: not app._view_refresh_running and "sender00002" in app.controller.query)
    assert app.controller.query == "sender00002"
    emails = [
        app.sender_tree.item(iid, "values")[0]
        for iid in app.sender_tree.get_children()
        if iid != "__all_senders__"
    ]
    assert emails == ["sender00002@example.com"]
    root.destroy()
    controller.close()


def test_finished_load_refresh_keeps_adaptive_throttle(cache_path):
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    app = SpamCleanerApp(root, controller=controller)
    app._busy = True
    app._view_refresh_pending = True
    app._last_view_refresh = time.monotonic()
    app._last_refresh_duration = 1.0
    started: list[int] = []
    app._start_background_view_refresh = lambda **kwargs: started.append(1)  # type: ignore[method-assign]
    app._finish_background_view_refresh()
    assert started == []
    assert app._view_refresh_pending is True
    root.destroy()
    controller.close()


def test_interactive_search_stays_background_when_idle(cache_path):
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    app = SpamCleanerApp(root, controller=controller)
    app._busy = False
    app._view_refresh_running = True
    app._interactive_refresh_pending = True
    sync_calls: list[int] = []
    background_calls: list[bool] = []
    app.refresh_views = lambda: sync_calls.append(1)  # type: ignore[method-assign]
    app._start_background_view_refresh = (  # type: ignore[method-assign]
        lambda interactive=False: background_calls.append(interactive)
    )
    app._view_refresh_running = False
    app._poll_queue()
    assert sync_calls == []
    assert background_calls == [True]
    root.destroy()
    controller.close()


def test_message_sort_during_inflight_job_is_not_overwritten(cache_path):
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    _fill(controller, 30, 3)
    app = SpamCleanerApp(root, controller=controller)
    app.refresh_views()
    snapshot = app._view_snapshot()
    snapshot["generation"] = app._view_generation
    stale = app._compute_view_model(snapshot)
    app._sort_messages_by_column("subject")
    app._view_refresh_running = True
    app._ui_queue.put(("views", stale))
    app._poll_queue()
    _pump(root, 1.5, done=lambda: not app._view_refresh_running)
    subjects = [app.message_tree.item(iid, "values")[1] for iid in app.message_tree.get_children()]
    assert subjects == sorted(subjects, key=str.lower, reverse=app.controller.message_sort_desc)
    root.destroy()
    controller.close()


def test_sender_selection_does_not_rebuild_sender_tree(cache_path):
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    _fill(controller, 80, 4)
    app = SpamCleanerApp(root, controller=controller)
    app.refresh_views()
    before = app.sender_tree.get_children()
    calls = {"n": 0}
    original = app.controller.cached_sender_groups

    def spy(*args, **kwargs):
        calls["n"] += 1
        return original(*args, **kwargs)

    app.controller.cached_sender_groups = spy  # type: ignore[method-assign]
    app.sender_tree.selection_set("sender00001@example.com")
    app._on_sender_selected()
    _pump(root, 1.5, done=lambda: bool(app.message_tree.get_children()) and not app._view_refresh_running)
    assert calls["n"] == 0
    assert app.sender_tree.get_children() == before
    root.destroy()
    controller.close()


def test_filtered_selected_count_matches_quick_filter(cache_path):
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    _fill(controller, 30, 3)
    app = SpamCleanerApp(root, controller=controller)
    app.refresh_views()
    app.search_var.set("Subject 1 ")
    app._start_background_view_refresh(interactive=True)
    _pump(root, 1.5, done=lambda: not app._view_refresh_running)
    app.sender_tree.selection_set("sender00001@example.com")
    app._on_sender_selected()
    _pump(root, 1.5, done=lambda: not app._view_refresh_running)
    shown = len(app.message_tree.get_children())
    true_count = controller.selected_message_count(
        ["sender00001@example.com"], query=app.search_var.get()
    )
    unfiltered = controller.cache.count_messages_for_senders(
        controller.account_key, "INBOX", ["sender00001@example.com"]
    )
    assert true_count == shown
    assert true_count < unfiltered
    assert f"{true_count} message(s)" in app.status_var.get()
    root.destroy()
    controller.close()


def test_all_senders_status_notes_the_message_cap(cache_path):
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    _fill(controller, 2100, 5)
    app = SpamCleanerApp(root, controller=controller)
    app.refresh_views()
    assert "Showing first 2000 of 2100" in app.status_var.get()
    root.destroy()
    controller.close()


def test_load_end_does_not_rebuild_views_on_the_tk_thread(cache_path):
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    _fill(controller, 40, 4)
    app = SpamCleanerApp(root, controller=controller)
    app.refresh_views()
    sync_calls: list[int] = []
    original = app.refresh_views

    def spy() -> None:
        sync_calls.append(1)
        original()

    app.refresh_views = spy  # type: ignore[method-assign]
    app._busy = False
    app._view_refresh_pending = True
    app._view_refresh_running = False
    app._poll_queue()
    _pump(root, 1.5, done=lambda: not app._view_refresh_running)
    assert sync_calls == []
    root.destroy()
    controller.close()


def test_selection_only_refresh_keeps_pending_full_refresh(cache_path):
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    _fill(controller, 20, 2)
    app = SpamCleanerApp(root, controller=controller)
    app.refresh_views()
    app._view_refresh_pending = True
    app._start_background_view_refresh(interactive=True, selection_only=True)
    assert app._view_refresh_pending is True
    _pump(root, 1.5, done=lambda: not app._view_refresh_running)
    root.destroy()
    controller.close()


def test_folder_switch_clears_the_previous_sender_list(cache_path):
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    _fill(controller, 20, 2)
    app = SpamCleanerApp(root, controller=controller)
    app.refresh_views()
    assert app.sender_tree.get_children()
    app.folder_var.set("Spam")
    app._on_folder_changed()
    assert app.sender_tree.get_children() == ()
    assert app.message_tree.get_children() == ()
    assert app._displayed_list_matches_folder() is False
    root.destroy()
    controller.close()


def test_selection_mismatch_does_not_paint_stale_messages(cache_path):
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    _fill(controller, 30, 3)
    app = SpamCleanerApp(root, controller=controller)
    app.refresh_views()
    app.sender_tree.selection_set("sender00001@example.com")
    model = app._compute_selection_model({**app._view_snapshot(), "generation": app._view_generation})
    app.sender_tree.selection_set("sender00002@example.com")
    app._painted_selection = ("sender00002@example.com",)
    app._apply_view_model(model, background=True)
    assert app.message_tree.get_children() == ()
    assert app._selection_refresh_pending or app._view_refresh_running
    _pump(root, 1.5, done=lambda: not app._view_refresh_running and bool(app.message_tree.get_children()))
    for iid in app.message_tree.get_children():
        assert "sender00002@example.com" in app.message_tree.item(iid, "values")[2]
    root.destroy()
    controller.close()


def test_folder_dropdown_is_disabled_while_busy(cache_path):
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    app = SpamCleanerApp(root, controller=controller)
    app._set_busy(True)
    assert str(app.folder_combo.cget("state")) == "disabled"
    app.folder_var.set("Spam")
    app._on_folder_changed()
    assert controller.folder == FolderId.INBOX
    app._set_busy(False)
    root.destroy()
    controller.close()


def test_preview_says_loading_unless_the_connection_is_busy(cache_path):
    from email_cleanup_tool.backends.imap import ImapBackend
    from tests.fakes import FakeIMAP, FakeImapMessage

    fake = FakeIMAP(
        [
            FakeImapMessage(
                1,
                "Sender <sender00000@example.com>",
                "Subject 0 unique-token",
                "Sat, 20 Dec 2026 10:00:00 +0000",
                1000,
                "hello-body",
                2001,
                "INBOX",
            )
        ]
    )
    backend = ImapBackend(
        username="user@example.com",
        password="secret",
        host="imap.example.com",
        imap_factory=lambda: fake,
    )
    backend.connect()
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    controller.folder = FolderId.INBOX
    controller.connect(backend)
    controller.load_page(resume=False)
    app = SpamCleanerApp(root, controller=controller)
    app.refresh_views()
    app.sender_tree.selection_set("sender00000@example.com")
    app._on_sender_selected()
    _pump(root, 1.5, done=lambda: bool(app.message_tree.get_children()) and not app._view_refresh_running)
    rows = app.message_tree.get_children()
    assert rows
    app.message_tree.selection_set(rows[0])
    app._on_message_selected()
    shown = app.preview_text.get("1.0", "end")
    assert "Loading message…" in shown or "hello-body" in shown
    assert "Waiting for the mailbox connection" not in shown
    _pump(root, 1.5, done=lambda: "hello-body" in app.preview_text.get("1.0", "end"))
    assert "hello-body" in app.preview_text.get("1.0", "end")

    calls = {"n": 0}
    original = backend.get_message_body

    def flaky(folder, msg_id):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("preview failed")
        return original(folder, msg_id)

    backend.get_message_body = flaky  # type: ignore[method-assign]
    app._body_cache.clear()
    app._on_message_selected()
    _pump(root, 1.5, done=lambda: "Could not load this message" in app.preview_text.get("1.0", "end"))
    assert "Could not load this message" in app.preview_text.get("1.0", "end")
    assert app._body_cache == {}
    app._on_message_selected()
    _pump(root, 1.5, done=lambda: "hello-body" in app.preview_text.get("1.0", "end"))
    assert "hello-body" in app.preview_text.get("1.0", "end")
    root.destroy()
    controller.close()


def test_quick_filter_matches_unicode_case(controller):
    controller.backend = _FakeBackend()
    controller.folder = FolderId.INBOX
    controller.cache.upsert_messages(
        controller.account_key,
        "INBOX",
        [
            SpamMessage(
                msg_id="1",
                sender_email="anna@example.com",
                display_name="Änna",
                subject="Ärger im Büro",
                date=datetime(2026, 12, 2, tzinfo=timezone.utc),
                size_bytes=100,
            )
        ],
    )
    controller.query = "ärger"
    groups = controller.cached_sender_groups()
    assert [group.email for group in groups] == ["anna@example.com"]
    messages = controller.cached_messages()
    assert messages and messages[0].subject == "Ärger im Büro"
