"""GUI layout and controller structure. Skips widget checks if Tk cannot open."""

from __future__ import annotations

import tkinter as tk

import pytest

from email_cleanup_tool.backends.demo import DemoBackend
from email_cleanup_tool.controller import SpamCleanerController
from email_cleanup_tool.models import DeleteMode, DeleteScope, FolderId
from email_cleanup_tool.ui.app import ALL_SENDERS_IID, SpamCleanerApp
from email_cleanup_tool.ui.dialogs import DeleteConfirmDialog


def _tk_or_skip():
    try:
        root = tk.Tk()
        root.withdraw()
        return root
    except tk.TclError:
        pytest.skip("Tk display is unavailable")


def test_controller_structure_without_gui(controller):
    controller.folder = FolderId.SPAM
    controller.connect(DemoBackend())
    controller.preload_until_complete()
    assert hasattr(controller, "cached_sender_groups")
    assert hasattr(controller, "resolve_delete_ids")
    assert controller.indexed_count() >= 25
    resolved = controller.resolve_delete_ids(
        ["promo@deals-blast.example"], DeleteScope.ALL_IN_FOLDER
    )
    assert resolved.ids


def test_three_pane_layout_columns_and_toolbar(cache_path):
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    app = SpamCleanerApp(root, controller=controller)
    root.update_idletasks()
    assert root.title() == "Email Cleanup Tool"
    assert app.folder_var.get() == "Inbox"
    assert controller.folder is FolderId.INBOX

    # Toolbar actions
    assert app.btn_connect.cget("text") == "Connect / Account"
    assert app.btn_refresh.cget("text") == "Refresh"
    assert app.page_size_entry.winfo_class() == "TEntry"
    assert app.page_size_var.get() == "1000"
    assert app.btn_header_ok.cget("text") == "OK"
    assert app.btn_load_more.cget("text") == "Load More"
    assert app.btn_preload.cget("text") == "Pre-load Index"
    assert app.btn_stop.cget("text") == "Stop / Cancel"
    assert "Delete All from Sender" in app.btn_delete.cget("text")
    assert app.progress_bar.winfo_class() == "TProgressbar"
    assert str(app.progress_bar.cget("orient")) == "horizontal"

    # Sender pane columns, including Size (MB)
    sender_cols = app.sender_tree.cget("columns")
    assert sender_cols == ("email", "name", "count", "size", "date")
    assert app.sender_tree.heading("size")["text"] == "Size (MB)"

    # Message pane columns
    message_cols = app.message_tree.cget("columns")
    assert message_cols == ("keep", "subject", "from", "date", "size")

    # Classic paned layout exists
    paned = [child for child in root.winfo_children() if isinstance(child, tk.PanedWindow) or child.winfo_class() == "TPanedwindow"]
    assert paned

    # Demo connect through the controller and paint the sender list
    controller.folder = FolderId.SPAM
    app.folder_var.set("Spam")
    controller.connect(DemoBackend())
    controller.preload_until_complete()
    app.refresh_views()
    children = app.sender_tree.get_children()
    assert children[0] == ALL_SENDERS_IID
    assert len(children) >= 9
    first_sender = children[1]
    values = app.sender_tree.item(first_sender, "values")
    assert values[3].endswith(" MB") or values[3].endswith(" KB")

    app.sender_tree.selection_set(first_sender)
    app._on_sender_selected()
    deadline = __import__("time").time() + 2.0
    while __import__("time").time() < deadline and not app.message_tree.get_children():
        root.update()
        __import__("time").sleep(0.02)
    assert app.message_tree.get_children()

    root.destroy()
    controller.close()


def test_delete_confirmation_dialog_lists_counts_and_mb(cache_path):
    root = _tk_or_skip()
    dialog = DeleteConfirmDialog(
        root,
        senders=["promo@deals-blast.example"],
        loaded_count=6,
        loaded_bytes=int(0.25 * 1024 * 1024),
        folder_label="Spam",
        mode=DeleteMode.TRASH,
    )
    root.update_idletasks()
    texts = []

    def walk(widget):
        try:
            texts.append(str(widget.cget("text")))
        except tk.TclError:
            pass
        for child in widget.winfo_children():
            walk(child)

    walk(dialog)
    blob = " ".join(texts)
    assert "0.25 MB" in blob
    assert "ALL emails" in blob
    dialog.destroy()
    root.destroy()


def test_import_and_instantiate_gui_smoke(cache_path):
    root = _tk_or_skip()
    controller = SpamCleanerController(cache_path=cache_path)
    app = SpamCleanerApp(root, controller=controller)
    root.update_idletasks()
    assert app.status_var.get()
    root.destroy()
    controller.close()
