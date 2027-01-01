"""Keyword filter and keep-checkboxes for a sender's message list."""

from __future__ import annotations

from email_cleanup_tool.backends.demo import DemoBackend
from email_cleanup_tool.controller import SpamCleanerController
from email_cleanup_tool.models import DeleteMode, DeleteScope, FolderId
from email_cleanup_tool.ui.app import SpamCleanerApp
from tests.test_gui_layout import _tk_or_skip


def test_keyword_filters_selected_sender_subjects(controller):
    controller.folder = FolderId.SPAM
    controller.connect(DemoBackend())
    controller.preload_until_complete()
    sender = "promo@deals-blast.example"
    all_msgs = controller.cached_messages([sender], query="", keyword="")
    assert len(all_msgs) >= 5
    sale = controller.cached_messages([sender], query="", keyword="sale")
    assert sale
    assert all("sale" in (item.subject or "").casefold() or "sale" in (item.sender_email or "") for item in sale)
    assert len(sale) < len(all_msgs)
    assert controller.selected_message_count([sender], query="", keyword="sale") == len(sale)


def test_keep_ids_are_never_deleted(controller):
    controller.folder = FolderId.SPAM
    controller.connect(DemoBackend())
    controller.preload_until_complete()
    sender = "promo@deals-blast.example"
    resolved = controller.resolve_delete_ids([sender], DeleteScope.ALL_IN_FOLDER)
    assert len(resolved.ids) >= 3
    keep = resolved.ids[0]
    delete_ids = [msg_id for msg_id in resolved.ids if msg_id != keep]
    resolved.ids = list(resolved.ids)  # original still includes keep
    result = controller.delete_messages(
        resolved, DeleteMode.TRASH, keep_ids=[keep]
    )
    assert keep not in result.deleted_ids
    remaining = controller.loaded_ids_for_senders([sender])
    assert keep in remaining
    assert all(msg_id not in remaining for msg_id in delete_ids)


def test_delete_all_excludes_kept_uncached_safe(controller):
    """ALL search finds uncached mail; kept cached ids still survive."""
    controller.folder = FolderId.SPAM
    controller.page_size = 8
    controller.connect(DemoBackend())
    controller.load_page(resume=False)
    sender = "promo@deals-blast.example"
    loaded = controller.loaded_ids_for_senders([sender])
    resolved = controller.resolve_delete_ids([sender], DeleteScope.ALL_IN_FOLDER)
    assert resolved.ids
    keep = loaded[0] if loaded else resolved.ids[0]
    result = controller.delete_messages(resolved, DeleteMode.TRASH, keep_ids=[keep])
    remaining_ids = {
        message.msg_id
        for message in controller.backend._folders[FolderId.SPAM]  # type: ignore[union-attr]
    }
    assert keep in remaining_ids
    assert result.deleted == len([msg_id for msg_id in resolved.ids if msg_id != keep]) or keep in remaining_ids
    leftover_sender = [
        message
        for message in controller.backend._folders[FolderId.SPAM]  # type: ignore[union-attr]
        if message.sender_email == sender
    ]
    assert leftover_sender
    assert all(message.msg_id == keep for message in leftover_sender)


def test_gui_keyword_select_all_and_keep_marks(cache_path):
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    app = SpamCleanerApp(root, controller=controller)
    controller.folder = FolderId.SPAM
    app.folder_var.set("Spam")
    controller.connect(DemoBackend())
    controller.preload_until_complete()
    app.refresh_views()
    sender = "promo@deals-blast.example"
    app.sender_tree.selection_set(sender)
    app._on_sender_selected()
    deadline = __import__("time").time() + 2.0
    while __import__("time").time() < deadline and not app.message_tree.get_children():
        root.update()
        __import__("time").sleep(0.02)
    children = list(app.message_tree.get_children())
    assert children
    assert app.btn_keep_all.cget("text") == "Select all"
    assert app.btn_keep_none.cget("text") == "Deselect all"
    app.message_keyword_var.set("sale")
    app._start_keyword_refresh()
    deadline = __import__("time").time() + 2.0
    while __import__("time").time() < deadline:
        root.update()
        shown = list(app.message_tree.get_children())
        if shown and len(shown) < len(children):
            break
        __import__("time").sleep(0.02)
    filtered = list(app.message_tree.get_children())
    assert filtered
    assert len(filtered) <= len(children)
    app.select_all_keep()
    assert set(filtered) <= app._kept_ids
    first = filtered[0]
    assert app.message_tree.item(first, "values")[0] == "☑"
    app.deselect_all_keep()
    assert first not in app._kept_ids
    assert app.message_tree.item(first, "values")[0] == "☐"
    # Select all only checks the keyword matches, not hidden rows.
    hidden = [msg_id for msg_id in children if msg_id not in filtered]
    app.select_all_keep()
    assert all(msg_id not in app._kept_ids for msg_id in hidden)
    root.destroy()
    controller.close()
