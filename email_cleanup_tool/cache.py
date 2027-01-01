"""Local SQLite header cache with resumable per-folder sync cursors.

Only lightweight metadata is stored: account, folder, message id, sender,
subject, date, and exact ``size_bytes``. Bodies stay on the server and are
fetched when the reading pane needs them. The database lives in a user-local
directory and is gitignored.
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Optional, Sequence

from .headers import format_display_date, normalize_email
from .models import PageCursor, SenderGroup, SpamMessage, SyncState
from .paths import default_cache_path


SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    account_key TEXT NOT NULL,
    folder TEXT NOT NULL,
    msg_id TEXT NOT NULL,
    sender_email TEXT NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    subject TEXT NOT NULL DEFAULT '',
    date_iso TEXT NOT NULL DEFAULT '',
    timestamp REAL NOT NULL DEFAULT 0,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    search_fold TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (account_key, folder, msg_id)
);

CREATE INDEX IF NOT EXISTS idx_messages_sender
    ON messages (account_key, folder, sender_email);
CREATE INDEX IF NOT EXISTS idx_messages_timestamp
    ON messages (account_key, folder, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_messages_sender_timestamp
    ON messages (account_key, folder, sender_email, timestamp DESC);

CREATE TABLE IF NOT EXISTS sync_state (
    account_key TEXT NOT NULL,
    folder TEXT NOT NULL,
    cursor TEXT NOT NULL DEFAULT '',
    next_page_token TEXT,
    oldest_uid TEXT,
    newest_uid TEXT,
    total_indexed INTEGER NOT NULL DEFAULT 0,
    estimated_total INTEGER,
    last_sync_time TEXT NOT NULL DEFAULT '',
    complete INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (account_key, folder)
);
"""


def _parse_iso(value: str) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _unicode_casefold(value: object) -> str:
    """Unicode-aware case fold for Quick Filter. SQLite LOWER is ASCII-only."""
    return str(value or "").casefold()


def _search_fold(sender_email: str, display_name: str, subject: str) -> str:
    """Precomputed casefolded text used by Quick Filter."""
    return "\n".join(
        [
            sender_email or "",
            display_name or "",
            subject or "",
        ]
    ).casefold()


def _like_needle(query: str) -> str:
    """Build a substring LIKE pattern and escape SQLite wildcards."""
    text = (query or "").strip().casefold()
    text = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{text}%"


def _message_order_sql(order_column: str, descending: bool) -> str:
    """Whitelist ORDER BY fragments so callers cannot inject SQL."""
    direction = "DESC" if descending else "ASC"
    column = (order_column or "date").lower()
    if column == "subject":
        return f"subject COLLATE NOCASE {direction}, timestamp DESC"
    if column in {"from", "sender"}:
        return (
            "CASE WHEN TRIM(display_name) != '' THEN display_name ELSE sender_email END "
            f"COLLATE NOCASE {direction}, sender_email COLLATE NOCASE {direction}"
        )
    if column in {"size", "size_bytes"}:
        return f"size_bytes {direction}, timestamp DESC"
    return f"timestamp {direction}"


class HeaderCache:
    """Thread-safe SQLite store for lightweight message headers.

    A process-wide lock serializes reads and writes because the GUI loads
    pages on a background thread while the Tk thread refreshes sender lists.
    """

    def __init__(self, path: Optional[Path | str] = None) -> None:
        self.path = Path(path) if path else default_cache_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._read_lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.create_function("unicode_casefold", 1, _unicode_casefold)
        self._generation = 0
        self._known_ids: dict[tuple[str, str], set[str]] = {}
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._ensure_size_column_locked()
            self._ensure_search_column_locked()
            self._ensure_sync_columns_locked()
            self._normalize_cached_senders_locked()
            self._migrate_garbled_senders_locked()
            self._migrate_stale_senders_locked()
            self._backfill_search_fold_locked()
            self._ensure_indexes_locked()
            self._conn.commit()
        # A second WAL connection lets long UI reads run without holding the
        # write lock that preload uses for chunk saves.
        self._read_conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._read_conn.row_factory = sqlite3.Row
        self._read_conn.execute("PRAGMA query_only=ON")
        self._read_conn.create_function("unicode_casefold", 1, _unicode_casefold)

    @property
    def generation(self) -> int:
        """Increments whenever cached headers are inserted or deleted."""
        return self._generation

    def _ensure_size_column_locked(self) -> None:
        columns = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(messages)").fetchall()
        }
        if "size_bytes" not in columns:
            self._conn.execute(
                "ALTER TABLE messages ADD COLUMN size_bytes INTEGER NOT NULL DEFAULT 0"
            )

    def _ensure_search_column_locked(self) -> None:
        columns = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(messages)").fetchall()
        }
        if "search_fold" not in columns:
            self._conn.execute(
                "ALTER TABLE messages ADD COLUMN search_fold TEXT NOT NULL DEFAULT ''"
            )

    def _ensure_sync_columns_locked(self) -> None:
        columns = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(sync_state)").fetchall()
        }
        if "uidvalidity" not in columns:
            self._conn.execute(
                "ALTER TABLE sync_state ADD COLUMN uidvalidity TEXT NOT NULL DEFAULT ''"
            )
        if "newest_uid_migrated" not in columns:
            self._conn.execute(
                "ALTER TABLE sync_state ADD COLUMN newest_uid_migrated INTEGER NOT NULL DEFAULT 0"
            )
        if "reconcile_after_uid" not in columns:
            self._conn.execute(
                "ALTER TABLE sync_state ADD COLUMN reconcile_after_uid INTEGER NOT NULL DEFAULT 0"
            )

    def _normalize_cached_senders_locked(self) -> None:
        """Rewrite old quoted local-part rows so they group with the unquoted form."""
        rows = self._conn.execute(
            """
            SELECT account_key, folder, msg_id, sender_email FROM messages
            WHERE instr(sender_email, '"') > 0
            """
        ).fetchall()
        updates = []
        for row in rows:
            normalized = normalize_email(row["sender_email"]) or row["sender_email"]
            if normalized != row["sender_email"]:
                updates.append((normalized, row["account_key"], row["folder"], row["msg_id"]))
        if updates:
            self._conn.executemany(
                """
                UPDATE messages SET sender_email=?, search_fold=''
                WHERE account_key=? AND folder=? AND msg_id=?
                """,
                updates,
            )

    def _migrate_garbled_senders_locked(self) -> None:
        """One-time removal of sender addresses stored with U+FFFD.

        Display names and subjects can contain U+FFFD from a bad MIME
        encoded-word. Those rows stay. Only an untrustworthy sender address
        is dropped, and only once per cache file.
        """
        version = int(self._conn.execute("PRAGMA user_version").fetchone()[0] or 0)
        if version >= 2:
            return
        rows = self._conn.execute(
            """
            SELECT DISTINCT account_key, folder FROM messages
            WHERE instr(sender_email, ?) > 0
            """,
            ("\ufffd",),
        ).fetchall()
        if rows:
            self._conn.execute(
                "DELETE FROM messages WHERE instr(sender_email, ?) > 0",
                ("\ufffd",),
            )
            for row in rows:
                self._conn.execute(
                    """
                    UPDATE sync_state
                    SET complete=0, oldest_uid='', cursor=''
                    WHERE account_key=? AND folder=?
                    """,
                    (row["account_key"], row["folder"]),
                )
                self._known_ids.pop((row["account_key"], row["folder"]), None)
        self._conn.execute("PRAGMA user_version=2")

    def _migrate_stale_senders_locked(self) -> None:
        """One-time rewrite of sender values that are not usable mailboxes."""
        version = int(self._conn.execute("PRAGMA user_version").fetchone()[0] or 0)
        if version >= 3:
            return
        from .headers import UNKNOWN_SENDER, is_valid_mailbox, normalize_email

        rows = self._conn.execute(
            "SELECT DISTINCT sender_email FROM messages"
        ).fetchall()
        updates = []
        for row in rows:
            sender = row["sender_email"] or ""
            if sender == UNKNOWN_SENDER or is_valid_mailbox(sender):
                normalized = normalize_email(sender) if sender != UNKNOWN_SENDER else sender
                if normalized and normalized != sender and is_valid_mailbox(normalized):
                    updates.append((normalized, sender))
                continue
            updates.append((UNKNOWN_SENDER, sender))
        for new, old in updates:
            self._conn.execute(
                "UPDATE messages SET sender_email=?, search_fold='' WHERE sender_email=?",
                (new, old),
            )
        self._conn.execute("PRAGMA user_version=3")

    def _backfill_search_fold_locked(self) -> None:
        rows = self._conn.execute(
            """
            SELECT account_key, folder, msg_id, sender_email, display_name, subject, search_fold
            FROM messages
            WHERE search_fold = ''
            """
        ).fetchall()
        updates = []
        for row in rows:
            folded = _search_fold(row["sender_email"], row["display_name"], row["subject"])
            if folded != (row["search_fold"] or ""):
                updates.append((folded, row["account_key"], row["folder"], row["msg_id"]))
        if updates:
            self._conn.executemany(
                """
                UPDATE messages SET search_fold=?
                WHERE account_key=? AND folder=? AND msg_id=?
                """,
                updates,
            )

    def _ensure_indexes_locked(self) -> None:
        """Create indexes added after the first cache schema.

        ``CREATE INDEX IF NOT EXISTS`` is safe on existing databases and
        leaves every cached header row in place.
        """
        self._conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_messages_sender_timestamp
                ON messages (account_key, folder, sender_email, timestamp DESC)
            """
        )

    def close(self) -> None:
        with self._read_lock:
            self._read_conn.close()
        with self._lock:
            self._conn.close()

    def upsert_messages(
        self,
        account_key: str,
        folder: str,
        messages: Sequence[SpamMessage],
    ) -> int:
        if not messages:
            return 0
        rows = [
            (
                account_key,
                folder,
                message.msg_id,
                message.sender_email,
                message.display_name or "",
                message.subject or "",
                message.date_iso,
                message.timestamp,
                int(message.size_bytes or 0),
                _search_fold(
                    message.sender_email,
                    message.display_name or "",
                    message.subject or "",
                ),
            )
            for message in messages
        ]
        with self._lock:
            self._conn.executemany(
                """
                INSERT INTO messages (
                    account_key, folder, msg_id, sender_email,
                    display_name, subject, date_iso, timestamp, size_bytes, search_fold
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(account_key, folder, msg_id) DO UPDATE SET
                    sender_email=excluded.sender_email,
                    display_name=excluded.display_name,
                    subject=excluded.subject,
                    date_iso=excluded.date_iso,
                    timestamp=excluded.timestamp,
                    size_bytes=excluded.size_bytes,
                    search_fold=excluded.search_fold
                """,
                rows,
            )
            self._remember_ids_locked(account_key, folder, [message.msg_id for message in messages])
            self._refresh_indexed_count_locked(account_key, folder)
            self._conn.commit()
            # Bump only after commit so a WAL reader cannot cache pre-commit
            # rows under the new generation.
            self._generation += 1
        return len(rows)

    def delete_messages(
        self,
        account_key: str,
        folder: str,
        msg_ids: Sequence[str],
    ) -> int:
        if not msg_ids:
            return 0
        deleted = 0
        with self._lock:
            # SQLite has a default variable limit; chunk the IN clause.
            for start in range(0, len(msg_ids), 400):
                chunk = list(msg_ids[start : start + 400])
                placeholders = ",".join("?" for _ in chunk)
                cursor = self._conn.execute(
                    f"""
                    DELETE FROM messages
                    WHERE account_key=? AND folder=? AND msg_id IN ({placeholders})
                    """,
                    [account_key, folder, *chunk],
                )
                deleted += cursor.rowcount if cursor.rowcount and cursor.rowcount > 0 else 0
            self._forget_ids_locked(account_key, folder, msg_ids)
            self._refresh_indexed_count_locked(account_key, folder)
            self._conn.commit()
            self._generation += 1
        return deleted

    def delete_sender_messages(
        self,
        account_key: str,
        folder: str,
        sender_emails: Sequence[str],
    ) -> list[str]:
        if not sender_emails:
            return []
        ids: list[str] = []
        with self._lock:
            for email in sender_emails:
                rows = self._conn.execute(
                    """
                    SELECT msg_id FROM messages
                    WHERE account_key=? AND folder=? AND sender_email=?
                    """,
                    (account_key, folder, email),
                ).fetchall()
                ids.extend(row["msg_id"] for row in rows)
            if ids:
                for start in range(0, len(ids), 400):
                    chunk = ids[start : start + 400]
                    placeholders = ",".join("?" for _ in chunk)
                    self._conn.execute(
                        f"""
                        DELETE FROM messages
                        WHERE account_key=? AND folder=? AND msg_id IN ({placeholders})
                        """,
                        [account_key, folder, *chunk],
                    )
            self._forget_ids_locked(account_key, folder, ids)
            self._refresh_indexed_count_locked(account_key, folder)
            self._conn.commit()
            self._generation += 1
        return ids

    def list_senders(self, account_key: str, folder: str) -> list[SenderGroup]:
        """Return one aggregate row per sender.

        Walks the folder once, newest message first. Display names, counts,
        sizes, and latest dates match the old per-sender queries, without
        scanning the folder again for every address.
        """
        buckets: dict[str, dict] = {}
        with self._read_lock:
            rows = self._read_conn.execute(
                """
                SELECT sender_email, display_name, date_iso, timestamp, size_bytes
                FROM messages
                WHERE account_key=? AND folder=?
                ORDER BY timestamp DESC
                """,
                (account_key, folder),
            )
            for row in rows:
                email = row["sender_email"]
                bucket = buckets.get(email)
                if bucket is None:
                    bucket = {
                        "count": 0,
                        "size_bytes": 0,
                        "latest_ts": float(row["timestamp"] or 0),
                        "latest_iso": row["date_iso"] or "",
                        "names": [],
                        "seen": set(),
                        "primary": "",
                    }
                    buckets[email] = bucket
                bucket["count"] += 1
                bucket["size_bytes"] += int(row["size_bytes"] or 0)
                name = (row["display_name"] or "").strip()
                if name and name.lower() not in bucket["seen"]:
                    bucket["seen"].add(name.lower())
                    bucket["names"].append(name)
                    if not bucket["primary"]:
                        bucket["primary"] = name
        groups: list[SenderGroup] = []
        for email, bucket in buckets.items():
            groups.append(
                SenderGroup(
                    email=email,
                    display_name=bucket["primary"],
                    display_names=list(bucket["names"]),
                    count=int(bucket["count"]),
                    latest_date=_parse_iso(bucket["latest_iso"]),
                    latest_timestamp=float(bucket["latest_ts"]),
                    size_bytes=int(bucket["size_bytes"]),
                )
            )
        return groups

    def sender_emails_matching_query(self, account_key: str, folder: str, query: str) -> set[str]:
        """Return sender addresses whose email, name, or subject contains ``query``."""
        needle = (query or "").strip()
        if not needle:
            return set()
        pattern = _like_needle(needle)
        with self._read_lock:
            rows = self._read_conn.execute(
                """
                SELECT DISTINCT sender_email FROM messages
                WHERE account_key=? AND folder=?
                  AND search_fold LIKE ? ESCAPE '\\'
                """,
                (account_key, folder, pattern),
            ).fetchall()
        return {row["sender_email"] for row in rows}

    def subjects_by_sender(self, account_key: str, folder: str) -> dict[str, list[str]]:
        mapping: dict[str, list[str]] = {}
        with self._read_lock:
            rows = self._read_conn.execute(
                """
                SELECT sender_email, subject FROM messages
                WHERE account_key=? AND folder=?
                """,
                (account_key, folder),
            ).fetchall()
        for row in rows:
            mapping.setdefault(row["sender_email"], []).append(row["subject"] or "")
        return mapping

    def list_messages(
        self,
        account_key: str,
        folder: str,
        sender_emails: Optional[Sequence[str]] = None,
        limit: Optional[int] = None,
        order_column: str = "date",
        descending: bool = True,
        query: str = "",
        keyword: str = "",
    ) -> list[SpamMessage]:
        sql = """
            SELECT msg_id, sender_email, display_name, subject, date_iso, timestamp, size_bytes
            FROM messages
            WHERE account_key=? AND folder=?
        """
        params: list[object] = [account_key, folder]
        if sender_emails:
            placeholders = ",".join("?" for _ in sender_emails)
            sql += f" AND sender_email IN ({placeholders})"
            params.extend(sender_emails)
        needle = (query or "").strip()
        if needle:
            pattern = _like_needle(needle)
            sql += " AND search_fold LIKE ? ESCAPE '\\'"
            params.append(pattern)
        keyword_text = (keyword or "").strip()
        if keyword_text:
            # Message-list keyword search is subject-first, and still matches
            # the precomputed fold so From/name hits stay findable.
            sql += " AND (unicode_casefold(subject) LIKE ? ESCAPE '\\' OR search_fold LIKE ? ESCAPE '\\')"
            pattern = _like_needle(keyword_text)
            params.extend([pattern, pattern])
        sql += " ORDER BY " + _message_order_sql(order_column, descending)
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
        with self._read_lock:
            rows = self._read_conn.execute(sql, params).fetchall()
        messages: list[SpamMessage] = []
        for row in rows:
            messages.append(
                SpamMessage(
                    msg_id=row["msg_id"],
                    sender_email=row["sender_email"],
                    display_name=row["display_name"] or "",
                    subject=row["subject"] or "",
                    date=_parse_iso(row["date_iso"]),
                    date_raw=row["date_iso"] or "",
                    size_bytes=int(row["size_bytes"] or 0),
                )
            )
        return messages

    def message_ids_for_senders(
        self,
        account_key: str,
        folder: str,
        sender_emails: Sequence[str],
    ) -> list[str]:
        if not sender_emails:
            return []
        placeholders = ",".join("?" for _ in sender_emails)
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT msg_id FROM messages
                WHERE account_key=? AND folder=? AND sender_email IN ({placeholders})
                """,
                [account_key, folder, *sender_emails],
            ).fetchall()
        return [row["msg_id"] for row in rows]

    def total_size_bytes(
        self,
        account_key: str,
        folder: str,
        sender_emails: Optional[Sequence[str]] = None,
        msg_ids: Optional[Sequence[str]] = None,
    ) -> int:
        sql = "SELECT COALESCE(SUM(size_bytes), 0) AS n FROM messages WHERE account_key=? AND folder=?"
        params: list[object] = [account_key, folder]
        if sender_emails:
            placeholders = ",".join("?" for _ in sender_emails)
            sql += f" AND sender_email IN ({placeholders})"
            params.extend(sender_emails)
        if msg_ids:
            total = 0
            with self._lock:
                for start in range(0, len(msg_ids), 400):
                    chunk = list(msg_ids[start : start + 400])
                    placeholders = ",".join("?" for _ in chunk)
                    row = self._conn.execute(
                        sql + f" AND msg_id IN ({placeholders})",
                        [*params, *chunk],
                    ).fetchone()
                    total += int(row["n"] if row else 0)
            return total
        with self._read_lock:
            row = self._read_conn.execute(sql, params).fetchone()
        return int(row["n"] if row else 0)

    def count_messages(self, account_key: str, folder: str) -> int:
        with self._lock:
            known = self._known_ids.get((account_key, folder))
            if known is not None:
                return len(known)
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM messages WHERE account_key=? AND folder=?",
                (account_key, folder),
            ).fetchone()
        return int(row["n"] if row else 0)

    def count_senders(self, account_key: str, folder: str) -> int:
        with self._read_lock:
            row = self._read_conn.execute(
                """
                SELECT COUNT(DISTINCT sender_email) AS n
                FROM messages WHERE account_key=? AND folder=?
                """,
                (account_key, folder),
            ).fetchone()
        return int(row["n"] if row else 0)

    def get_sync_state(self, account_key: str, folder: str) -> SyncState:
        # Preload bookkeeping stays on the write connection so a long UI scan
        # on the reader cannot stall every page.
        with self._lock:
            row = self._conn.execute(
                """
                SELECT * FROM sync_state WHERE account_key=? AND folder=?
                """,
                (account_key, folder),
            ).fetchone()
        if not row:
            return SyncState(account_key=account_key, folder=folder, cursor=PageCursor())
        cursor = PageCursor.from_storage(row["cursor"])
        if row["next_page_token"]:
            cursor.token = row["next_page_token"]
        if row["oldest_uid"]:
            cursor.oldest_uid = row["oldest_uid"]
        if row["newest_uid"]:
            cursor.newest_uid = row["newest_uid"]
        cursor.complete = bool(row["complete"])
        return SyncState(
            account_key=account_key,
            folder=folder,
            cursor=cursor,
            total_indexed=int(row["total_indexed"] or 0),
            estimated_total=row["estimated_total"],
            last_sync_time=row["last_sync_time"] or "",
            complete=bool(row["complete"]),
            uidvalidity=str(row["uidvalidity"] or "") if "uidvalidity" in row.keys() else "",
        )

    def save_sync_state(
        self,
        account_key: str,
        folder: str,
        cursor: PageCursor,
        estimated_total: Optional[int] = None,
        complete: Optional[bool] = None,
    ) -> SyncState:
        now = datetime.now(timezone.utc).isoformat()
        indexed = self.count_messages(account_key, folder)
        is_complete = cursor.complete if complete is None else complete
        with self._lock:
            existing = self._conn.execute(
                "SELECT estimated_total FROM sync_state WHERE account_key=? AND folder=?",
                (account_key, folder),
            ).fetchone()
            estimate = estimated_total
            if estimate is None and existing:
                estimate = existing["estimated_total"]
            self._conn.execute(
                """
                INSERT INTO sync_state (
                    account_key, folder, cursor, next_page_token, oldest_uid, newest_uid,
                    total_indexed, estimated_total, last_sync_time, complete
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(account_key, folder) DO UPDATE SET
                    cursor=excluded.cursor,
                    next_page_token=excluded.next_page_token,
                    oldest_uid=excluded.oldest_uid,
                    newest_uid=excluded.newest_uid,
                    total_indexed=excluded.total_indexed,
                    estimated_total=excluded.estimated_total,
                    last_sync_time=excluded.last_sync_time,
                    complete=excluded.complete
                """,
                (
                    account_key,
                    folder,
                    cursor.to_storage(),
                    cursor.token,
                    cursor.oldest_uid,
                    cursor.newest_uid,
                    indexed,
                    estimate,
                    now,
                    1 if is_complete else 0,
                ),
            )
            self._conn.commit()
        return self.get_sync_state(account_key, folder)

    def newest_uid_migrated(self, account_key: str, folder: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT newest_uid_migrated FROM sync_state WHERE account_key=? AND folder=?",
                (account_key, folder),
            ).fetchone()
        return bool(row and row["newest_uid_migrated"])

    def mark_newest_uid_migrated(self, account_key: str, folder: str) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO sync_state (account_key, folder, newest_uid_migrated)
                VALUES (?, ?, 1)
                ON CONFLICT(account_key, folder) DO UPDATE SET newest_uid_migrated=1
                """,
                (account_key, folder),
            )
            self._conn.commit()

    def reconcile_after_uid(self, account_key: str, folder: str) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT reconcile_after_uid FROM sync_state WHERE account_key=? AND folder=?",
                (account_key, folder),
            ).fetchone()
        return int(row["reconcile_after_uid"] or 0) if row else 0

    def set_reconcile_after_uid(self, account_key: str, folder: str, uid: int) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO sync_state (account_key, folder, reconcile_after_uid)
                VALUES (?, ?, ?)
                ON CONFLICT(account_key, folder) DO UPDATE SET reconcile_after_uid=excluded.reconcile_after_uid
                """,
                (account_key, folder, int(uid)),
            )
            self._conn.commit()

    def messages_by_ids(
        self, account_key: str, folder: str, msg_ids: Sequence[str]
    ) -> dict[str, SpamMessage]:
        found: dict[str, SpamMessage] = {}
        if not msg_ids:
            return found
        with self._read_lock:
            for start in range(0, len(msg_ids), 400):
                chunk = list(msg_ids[start : start + 400])
                placeholders = ",".join("?" for _ in chunk)
                rows = self._read_conn.execute(
                    f"""
                    SELECT msg_id, sender_email, display_name, subject, date_iso, timestamp, size_bytes
                    FROM messages
                    WHERE account_key=? AND folder=? AND msg_id IN ({placeholders})
                    """,
                    [account_key, folder, *chunk],
                ).fetchall()
                for row in rows:
                    found[row["msg_id"]] = SpamMessage(
                        msg_id=row["msg_id"],
                        sender_email=row["sender_email"],
                        display_name=row["display_name"] or "",
                        subject=row["subject"] or "",
                        date=_parse_iso(row["date_iso"]),
                        date_raw=row["date_iso"] or "",
                        size_bytes=int(row["size_bytes"] or 0),
                    )
        return found

    def count_matching_messages(
        self,
        account_key: str,
        folder: str,
        sender_emails: Optional[Sequence[str]] = None,
        query: str = "",
        keyword: str = "",
    ) -> int:
        sql = "SELECT COUNT(*) AS n FROM messages WHERE account_key=? AND folder=?"
        params: list[object] = [account_key, folder]
        if sender_emails:
            placeholders = ",".join("?" for _ in sender_emails)
            sql += f" AND sender_email IN ({placeholders})"
            params.extend(sender_emails)
        needle = (query or "").strip()
        if needle:
            sql += " AND search_fold LIKE ? ESCAPE '\\'"
            params.append(_like_needle(needle))
        keyword_text = (keyword or "").strip()
        if keyword_text:
            sql += " AND (unicode_casefold(subject) LIKE ? ESCAPE '\\' OR search_fold LIKE ? ESCAPE '\\')"
            pattern = _like_needle(keyword_text)
            params.extend([pattern, pattern])
        with self._read_lock:
            row = self._read_conn.execute(sql, params).fetchone()
        return int(row["n"] if row else 0)

    def set_uidvalidity(self, account_key: str, folder: str, uidvalidity: str) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO sync_state (account_key, folder, uidvalidity)
                VALUES (?, ?, ?)
                ON CONFLICT(account_key, folder) DO UPDATE SET uidvalidity=excluded.uidvalidity
                """,
                (account_key, folder, str(uidvalidity or "")),
            )
            self._conn.commit()

    def reset_folder(self, account_key: str, folder: str) -> None:
        """Drop local cache rows for one folder. Server mail is not touched."""
        with self._lock:
            self._conn.execute(
                "DELETE FROM messages WHERE account_key=? AND folder=?",
                (account_key, folder),
            )
            self._conn.execute(
                "DELETE FROM sync_state WHERE account_key=? AND folder=?",
                (account_key, folder),
            )
            self._known_ids.pop((account_key, folder), None)
            self._conn.commit()
            self._generation += 1

    def max_cached_uid(self, account_key: str, folder: str) -> Optional[int]:
        ids = [
            int(msg_id)
            for msg_id in self.known_ids(account_key, folder)
            if str(msg_id).isdigit()
        ]
        return max(ids) if ids else None

    def count_messages_for_senders(
        self, account_key: str, folder: str, sender_emails: Sequence[str]
    ) -> int:
        if not sender_emails:
            return 0
        placeholders = ",".join("?" for _ in sender_emails)
        with self._read_lock:
            row = self._read_conn.execute(
                f"""
                SELECT COUNT(*) AS n FROM messages
                WHERE account_key=? AND folder=? AND sender_email IN ({placeholders})
                """,
                [account_key, folder, *sender_emails],
            ).fetchone()
        return int(row["n"] if row else 0)

    def known_ids(self, account_key: str, folder: str) -> set[str]:
        """Return cached message ids, loading them from SQLite only once per folder."""
        key = (account_key, folder)
        with self._lock:
            cached = self._known_ids.get(key)
            if cached is not None:
                return cached
            rows = self._conn.execute(
                "SELECT msg_id FROM messages WHERE account_key=? AND folder=?",
                (account_key, folder),
            ).fetchall()
            loaded = {row["msg_id"] for row in rows}
            self._known_ids[key] = loaded
            return loaded

    def _remember_ids_locked(self, account_key: str, folder: str, msg_ids: Sequence[str]) -> None:
        known = self._known_ids.get((account_key, folder))
        if known is not None:
            known.update(str(msg_id) for msg_id in msg_ids)

    def _forget_ids_locked(self, account_key: str, folder: str, msg_ids: Sequence[str]) -> None:
        known = self._known_ids.get((account_key, folder))
        if known is not None:
            known.difference_update(str(msg_id) for msg_id in msg_ids)

    def _refresh_indexed_count_locked(self, account_key: str, folder: str) -> None:
        known = self._known_ids.get((account_key, folder))
        if known is not None:
            count = len(known)
        else:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM messages WHERE account_key=? AND folder=?",
                (account_key, folder),
            ).fetchone()
            count = int(row["n"] if row else 0)
        self._conn.execute(
            """
            UPDATE sync_state SET total_indexed=?
            WHERE account_key=? AND folder=?
            """,
            (count, account_key, folder),
        )

    def format_latest(self, group: SenderGroup) -> str:
        return format_display_date(group.latest_date)
