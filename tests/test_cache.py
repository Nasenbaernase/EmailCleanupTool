"""SQLite cache schema, upserts, aggregation, cursors, and delete cleanup."""

from datetime import datetime, timezone

from email_cleanup_tool.cache import HeaderCache
from email_cleanup_tool.models import PageCursor, SpamMessage


def _msg(msg_id, email, size, day=1, name="Sender", subject="Hello"):
    return SpamMessage(
        msg_id=msg_id,
        sender_email=email,
        display_name=name,
        subject=subject,
        date=datetime(2026, 12, day, tzinfo=timezone.utc),
        size_bytes=size,
    )


def test_schema_creates_tables_and_indexes(cache_path):
    cache = HeaderCache(cache_path)
    with cache._lock:
        tables = {
            row["name"]
            for row in cache._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        indexes = {
            row["name"]
            for row in cache._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            )
        }
        columns = {
            row["name"]
            for row in cache._conn.execute("PRAGMA table_info(messages)")
        }
    cache.close()
    assert "messages" in tables
    assert "sync_state" in tables
    assert "idx_messages_sender" in indexes
    assert "idx_messages_timestamp" in indexes
    assert "size_bytes" in columns


def test_upsert_and_distinct_sender_aggregation(cache_path):
    cache = HeaderCache(cache_path)
    cache.upsert_messages(
        "demo",
        "SPAM",
        [
            _msg("a", "promo@deals-blast.example", 1000, 2, "Deals Blast"),
            _msg("b", "promo@deals-blast.example", 2500, 3, "Weekly Deals"),
            _msg("c", "winner@lottery-now.example", 8000, 1, "Prize"),
        ],
    )
    # Upsert the same id with a new size; count must stay 3.
    cache.upsert_messages(
        "demo",
        "SPAM",
        [_msg("a", "promo@deals-blast.example", 1500, 2, "Deals Blast")],
    )
    groups = {g.email: g for g in cache.list_senders("demo", "SPAM")}
    assert cache.count_messages("demo", "SPAM") == 3
    assert cache.count_senders("demo", "SPAM") == 2
    assert groups["promo@deals-blast.example"].count == 2
    assert groups["promo@deals-blast.example"].size_bytes == 4000
    assert cache.total_size_bytes("demo", "SPAM") == 12000
    cache.close()


def test_cursor_persistence_and_resume(cache_path):
    cache = HeaderCache(cache_path)
    cursor = PageCursor(token="page-2", oldest_uid="40", newest_uid="90", offset=500)
    cache.save_sync_state("imap:user@gmail.com", "INBOX", cursor, estimated_total=500000)
    cache.close()

    reopened = HeaderCache(cache_path)
    state = reopened.get_sync_state("imap:user@gmail.com", "INBOX")
    assert state.cursor.token == "page-2"
    assert state.cursor.oldest_uid == "40"
    assert state.cursor.newest_uid == "90"
    assert state.estimated_total == 500000
    assert state.complete is False
    reopened.close()


def test_delete_cleanup_updates_counts_and_sizes(cache_path):
    cache = HeaderCache(cache_path)
    cache.upsert_messages(
        "demo",
        "SPAM",
        [
            _msg("a", "promo@example.com", 1000),
            _msg("b", "promo@example.com", 2000),
            _msg("c", "other@example.com", 3000),
        ],
    )
    cache.delete_messages("demo", "SPAM", ["a", "b"])
    assert cache.count_messages("demo", "SPAM") == 1
    assert cache.count_senders("demo", "SPAM") == 1
    assert cache.total_size_bytes("demo", "SPAM") == 3000
    removed = cache.delete_sender_messages("demo", "SPAM", ["other@example.com"])
    assert removed == ["c"]
    assert cache.count_messages("demo", "SPAM") == 0
    cache.close()
