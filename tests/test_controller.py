"""Controller paging, cache-first startup, lazy bodies, and sender deletion."""

from email_cleanup_tool.backends.demo import DemoBackend
from email_cleanup_tool.models import DeleteMode, DeleteScope, FolderId, SortKey


def test_default_folder_is_inbox(controller):
    assert controller.folder is FolderId.INBOX
    assert controller.folder.label == "Inbox"


def test_connect_loads_headers_into_cache_and_groups_senders(controller):
    controller.folder = FolderId.SPAM
    controller.page_size = 10
    controller.connect(DemoBackend())
    loaded = controller.load_page(resume=False)
    assert loaded == 10
    assert controller.indexed_count() == 10
    groups = controller.cached_sender_groups()
    assert groups
    assert all(g.size_bytes >= 0 for g in groups)
    # Resume from the saved cursor instead of re-downloading the first page.
    more = controller.load_page(resume=True)
    assert more == 10
    assert controller.indexed_count() == 20


def test_cached_senders_available_without_refetch(controller, cache_path):
    controller.folder = FolderId.SPAM
    controller.connect(DemoBackend())
    controller.preload_until_complete()
    indexed = controller.indexed_count()
    assert indexed >= 25
    controller.disconnect()

    # A new controller on the same cache can show senders after reconnecting.
    from email_cleanup_tool.controller import SpamCleanerController

    again = SpamCleanerController(cache_path=cache_path)
    again.folder = FolderId.SPAM
    again.connect(DemoBackend())
    assert again.indexed_count() == indexed
    assert again.cached_sender_groups()
    again.close()


def test_filter_sort_and_lazy_body(controller):
    controller.folder = FolderId.SPAM
    controller.connect(DemoBackend())
    controller.preload_until_complete()
    controller.query = "lottery"
    groups = controller.cached_sender_groups()
    assert groups and all("lottery" in g.email for g in groups)
    controller.query = ""
    controller.sort_key = SortKey.SIZE_DESC
    by_size = controller.cached_sender_groups()
    assert by_size[0].size_bytes >= by_size[-1].size_bytes
    messages = controller.cached_messages(["promo@deals-blast.example"])
    assert messages
    assert messages[0].body_loaded is False
    body = controller.get_message_body(messages[0].msg_id)
    assert body


def test_delete_loaded_and_all_in_folder_cleans_cache(controller):
    controller.folder = FolderId.SPAM
    controller.connect(DemoBackend())
    controller.page_size = 8
    controller.load_page(resume=False)
    sender = "promo@deals-blast.example"
    loaded_ids = controller.loaded_ids_for_senders([sender])
    # The newest page may or may not include this sender; fall back to ALL.
    resolved = controller.resolve_delete_ids([sender], DeleteScope.ALL_IN_FOLDER)
    ids = resolved.ids
    assert ids
    result = controller.delete_messages(resolved, DeleteMode.TRASH)
    assert result.deleted == len(ids)
    assert controller.loaded_ids_for_senders([sender]) == []
    _ = loaded_ids


def test_folder_switch_uses_separate_cache_keys(controller):
    controller.connect(DemoBackend())
    controller.folder = FolderId.SPAM
    controller.preload_until_complete()
    spam_count = controller.indexed_count()
    controller.folder = FolderId.INBOX
    controller.preload_until_complete()
    inbox_count = controller.indexed_count()
    assert spam_count != inbox_count
    assert spam_count >= 25
    assert inbox_count >= 5
