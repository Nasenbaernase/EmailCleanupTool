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
    assert app.progress_var.get() == "Loaded 400 / 500000..."
    assert len(calls) == 1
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

    app.refresh_views = spy  # type: ignore[method-assign]
    app.search_var.set("s")
    app.search_var.set("se")
    app.search_var.set("sender")
    assert calls == []
    root.update()
    deadline = time.time() + 1.0
    while time.time() < deadline and not calls:
        root.update()
        time.sleep(0.02)
    assert calls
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
    assert calls == ["refresh"]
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
    rows = app.message_tree.get_children()
    assert rows
    for iid in rows:
        from_label = app.message_tree.item(iid, "values")[1]
        assert "sender00002@example.com" in from_label
    root.destroy()
    controller.close()
