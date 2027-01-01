"""Generic IMAP backend for Gmail and any other IMAP host (stdlib only)."""

from __future__ import annotations

import email
import imaplib
import re
import threading
from contextlib import contextmanager
from email.message import Message
from typing import Callable, Iterable, Optional, Sequence

from ..headers import (
    decode_header_bytes,
    decode_mime_header,
    is_untrustworthy_address,
    normalize_email,
    parse_date_header,
    parse_from_header,
    snippet_from_text,
)
from ..models import (
    DeleteMode,
    DeleteResult,
    FolderId,
    IdPage,
    PageCursor,
    PageResult,
    SpamMessage,
)
from ..queries import (
    IMAP_DELETE_BATCH,
    IMAP_FETCH_CHUNK,
    IMAP_UID_SEARCH_SPAN,
    IMAP_UID_SEARCH_SPAN_MAX,
    chunk_ids,
    imap_from_search,
    imap_xgm_raw_from_search,
)
from .base import BackendError, CancelCallback, ProgressCallback, SpamBackend

IMAP_HOST = "imap.gmail.com"
IMAP_PORT = 993
IMAP_STARTTLS_PORT = 143
FETCH_CHUNK = IMAP_FETCH_CHUNK
DELETE_BATCH = IMAP_DELETE_BATCH

_UID_RE = re.compile(rb"UID (\d+)", re.IGNORECASE)
_SIZE_RE = re.compile(rb"RFC822\.SIZE (\d+)", re.IGNORECASE)
_MSGID_RE = re.compile(rb"X-GM-MSGID (\d+)", re.IGNORECASE)

# RFC 6154 SPECIAL-USE plus common provider mailbox names.
SPAM_FALLBACKS = (
    "[Gmail]/Spam",
    "[Google Mail]/Spam",
    "[Gmail]/Spamverdacht",
    "[Gmail]/Correo no deseado",
    "Spam",
    "Junk",
    "Junk E-mail",
    "Junk Email",
    "Bulk Mail",
    "Bulk",
    "INBOX.Spam",
    "INBOX.Junk",
    "INBOX/Spam",
    "INBOX/Junk",
)
TRASH_FALLBACKS = (
    "[Gmail]/Trash",
    "[Google Mail]/Trash",
    "[Gmail]/Bin",
    "[Gmail]/Papierkorb",
    "[Gmail]/Papelera",
    "Trash",
    "Deleted Items",
    "Deleted Messages",
    "Deleted",
    "Bin",
    "INBOX.Trash",
    "INBOX/Trash",
)
INBOX_FALLBACKS = ("INBOX", "Inbox")

GMAIL_HOSTS = {"imap.gmail.com", "imap.googlemail.com"}

IMAP_PRESETS = {
    "Custom IMAP": {"host": "", "port": 993, "security": "ssl"},
    "Gmail": {"host": "imap.gmail.com", "port": 993, "security": "ssl"},
    "Outlook / Microsoft 365": {"host": "outlook.office365.com", "port": 993, "security": "ssl"},
    "Yahoo Mail": {"host": "imap.mail.yahoo.com", "port": 993, "security": "ssl"},
    "iCloud Mail": {"host": "imap.mail.me.com", "port": 993, "security": "ssl"},
    "Fastmail": {"host": "imap.fastmail.com", "port": 993, "security": "ssl"},
}


def normalize_security(value: Optional[str]) -> str:
    text = (value or "ssl").strip().lower().replace(" ", "")
    if text in {"starttls", "tls", "imap+starttls"}:
        return "starttls"
    return "ssl"


def _as_bytes(value: object) -> bytes:
    if isinstance(value, bytes):
        return value
    if isinstance(value, str):
        return value.encode("utf-8", errors="replace")
    return bytes(value)  # type: ignore[arg-type]


def parse_list_line(raw: object) -> tuple[str, str]:
    """Return (flags, mailbox_name) from an IMAP LIST/XLIST line."""
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
    flags = ""
    name = text
    if "(" in text and ")" in text:
        start = text.find("(")
        end = text.find(")", start)
        flags = text[start + 1 : end]
        rest = text[end + 1 :].strip()
        if rest.startswith('"') or rest.startswith("NIL") or rest[:1] in {"/", "."}:
            parts = rest.split(" ", 1)
            rest = parts[1] if len(parts) == 2 else rest
        name = rest.strip().strip('"')
    return flags, name


def extract_plain_text(raw_message: bytes) -> str:
    """Best-effort plain-text extraction from a full RFC822 payload."""
    try:
        parsed = email.message_from_bytes(raw_message)
    except Exception:
        return raw_message.decode("utf-8", errors="replace")
    return _plain_from_message(parsed)


def _plain_from_message(parsed: Message) -> str:
    if parsed.is_multipart():
        plain_parts: list[str] = []
        html_parts: list[str] = []
        for part in parsed.walk():
            ctype = (part.get_content_type() or "").lower()
            disp = str(part.get("Content-Disposition") or "").lower()
            if "attachment" in disp:
                continue
            payload = part.get_payload(decode=True)
            if payload is None:
                continue
            charset = part.get_content_charset() or "utf-8"
            try:
                text = payload.decode(charset, errors="replace")
            except LookupError:
                text = payload.decode("utf-8", errors="replace")
            if ctype == "text/plain":
                plain_parts.append(text)
            elif ctype == "text/html":
                html_parts.append(text)
        if plain_parts:
            return "\n".join(plain_parts).strip()
        if html_parts:
            return _strip_html("\n".join(html_parts))
        return ""
    payload = parsed.get_payload(decode=True)
    if payload is None:
        raw = parsed.get_payload()
        return str(raw or "")
    charset = parsed.get_content_charset() or "utf-8"
    try:
        text = payload.decode(charset, errors="replace")
    except LookupError:
        text = payload.decode("utf-8", errors="replace")
    if (parsed.get_content_type() or "").lower() == "text/html":
        return _strip_html(text)
    return text.strip()


def _strip_html(html: str) -> str:
    text = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", html)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = re.sub(r"&nbsp;", " ", text)
    text = re.sub(r"&amp;", "&", text)
    text = re.sub(r"&lt;", "<", text)
    text = re.sub(r"&gt;", ">", text)
    return re.sub(r"\s+", " ", text).strip()


def compact_uid_set(uids: Sequence[int] | Iterable[int]) -> str:
    """Turn UIDs into an IMAP set, collapsing consecutive runs to ranges."""
    ordered = sorted({int(uid) for uid in uids})
    if not ordered:
        return ""
    ranges: list[str] = []
    start = prev = ordered[0]
    for uid in ordered[1:]:
        if uid == prev + 1:
            prev = uid
            continue
        ranges.append(f"{start}:{prev}" if start != prev else str(start))
        start = prev = uid
    ranges.append(f"{start}:{prev}" if start != prev else str(start))
    return ",".join(ranges)


def parse_header_bytes(header_bytes: bytes) -> dict[str, str]:
    """Parse From/Subject/Date from raw header bytes without U+FFFD folding.

    Each header is decoded on its own, so a Latin-1 Subject cannot change how
    a UTF-8 From is read. Parsing stops at the blank line that ends headers.
    """
    raw = header_bytes or b""
    raw = raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    lines: list[bytes] = []
    for line in raw.split(b"\n"):
        if line == b"":
            break
        if line[:1] in {b" ", b"\t"} and lines:
            lines[-1] += b" " + line.strip()
        else:
            lines.append(line)
    found = {"from": "", "subject": "", "date": ""}
    for line in lines:
        if b":" not in line:
            continue
        name, _, value = line.partition(b":")
        key = name.decode("ascii", errors="ignore").strip().lower()
        if key in found and not found[key]:
            found[key] = decode_header_bytes(value.strip())
    return found


def discover_special_folders(
    listing: Sequence[object],
    spam_override: Optional[str] = None,
    trash_override: Optional[str] = None,
) -> dict[str, str]:
    """Pick Inbox / Spam / Trash names from LIST output.

    RFC 6154 ``\\Junk`` and ``\\Trash`` win when present. Otherwise common
    provider folder names are matched. Manual overrides always win.
    """
    parsed = [parse_list_line(item) for item in listing if item]
    names = [name for _flags, name in parsed]

    def find_by_flag(*flags: str) -> Optional[str]:
        needles = [flag.lower() for flag in flags]
        for mailbox_flags, name in parsed:
            lowered = mailbox_flags.lower()
            if any(needle in lowered for needle in needles):
                return name
        return None

    def first_existing(candidates: Sequence[str]) -> Optional[str]:
        lowered = {name.lower(): name for name in names}
        for candidate in candidates:
            if candidate.lower() in lowered:
                return lowered[candidate.lower()]
        return None

    spam = (spam_override or "").strip() or find_by_flag("\\junk", "\\spam") or first_existing(SPAM_FALLBACKS)
    trash = (trash_override or "").strip() or find_by_flag("\\trash") or first_existing(TRASH_FALLBACKS)
    inbox = find_by_flag("\\inbox") or first_existing(INBOX_FALLBACKS) or "INBOX"
    return {
        "inbox": inbox,
        "spam": spam or "Spam",
        "trash": trash or "",
    }


def _with_connection_lock(method):
    """Serialize every use of the shared IMAP connection."""

    def wrapped(self, *args, **kwargs):
        with self._hold_connection():
            return method(self, *args, **kwargs)

    wrapped.__name__ = method.__name__
    wrapped.__doc__ = method.__doc__
    return wrapped


class ImapBackend(SpamBackend):
    """IMAP client for any host that speaks IMAP over SSL/TLS or STARTTLS.

    Listing fetches ``UID``, ``RFC822.SIZE``, and header fields only. Bodies
    are loaded later with ``BODY.PEEK[]`` when the reading pane asks for them.
    """

    name = "IMAP (Any Email Host)"

    def __init__(
        self,
        username: str = "",
        password: str = "",
        host: str = IMAP_HOST,
        port: int = IMAP_PORT,
        security: str = "ssl",
        imap_factory: Optional[Callable[[], object]] = None,
        spam_folder: Optional[str] = None,
        trash_folder: Optional[str] = None,
        email_address: Optional[str] = None,
        app_password: Optional[str] = None,
    ) -> None:
        self.username = (username or email_address or "").strip()
        self.email_address = self.username  # backwards-compatible attribute
        self.host = (host or IMAP_HOST).strip() or IMAP_HOST
        self.security = normalize_security(security)
        self.port = int(port or (IMAP_STARTTLS_PORT if self.security == "starttls" else IMAP_PORT))
        raw_password = password or app_password or ""
        # Gmail App Passwords are often shown with spaces; other hosts keep them.
        self._password = raw_password.replace(" ", "") if self.is_gmail_host() else raw_password.strip()
        self._app_password = self._password
        self._imap_factory = imap_factory
        self.spam_folder_override = (spam_folder or "").strip() or None
        self.trash_folder_override = (trash_folder or "").strip() or None
        self._imap: Optional[object] = None
        self._folder_names: dict[FolderId, str] = {}
        self._trash_name: Optional[str] = None
        self._selected: Optional[str] = None
        self._capabilities: set[str] = set()
        self._uid_cache: dict[str, list[int]] = {}
        self._sender_uid_cache: dict[tuple[str, str], list[int]] = {}
        self._uidvalidity: dict[str, str] = {}
        self._uidvalidity_checks: dict[str, str] = {}
        self._session_wanted = False
        self._conn_lock = threading.RLock()
        self._connection_users = 0
        self._closing = False

    @contextmanager
    def _hold_connection(self):
        self._conn_lock.acquire()
        self._connection_users += 1
        try:
            yield
        finally:
            self._connection_users = max(0, self._connection_users - 1)
            self._conn_lock.release()

    def is_gmail_host(self) -> bool:
        return self.host.lower() in GMAIL_HOSTS

    def is_gmail_account(self) -> bool:
        if self.is_gmail_host():
            return True
        names = list(self._folder_names.values())
        if self._trash_name:
            names.append(self._trash_name)
        return any("[gmail]" in (name or "").lower() or "[google mail]" in (name or "").lower() for name in names)

    @_with_connection_lock
    def connect(self) -> None:
        self._closing = False
        if not self.username:
            raise BackendError("Enter the IMAP username or email address.")
        if not self._password:
            raise BackendError("Enter the mailbox password or App Password.")
        try:
            client = self._open_client()
            self._login_client(client)
            self._imap = client
            self._session_wanted = True
            self._load_capabilities()
            self._discover_folders()
        except BackendError:
            self.disconnect(closing=False)
            raise
        except imaplib.IMAP4.error as exc:
            self.disconnect(closing=False)
            hint = "Check the username and password."
            if self.is_gmail_host():
                hint = (
                    "Check the username and App Password. Personal Gmail accounts have IMAP always on. "
                    "If this is a Google Workspace account, ask the admin whether IMAP is allowed."
                )
            raise BackendError(f"Could not sign in over IMAP. {hint}") from exc
        except OSError as exc:
            self.disconnect(closing=False)
            raise BackendError(f"Network error connecting to {self.host}:{self.port}.") from exc
        except Exception as exc:
            self.disconnect(closing=False)
            raise BackendError(
                "Could not sign in over IMAP. Confirm the host, security mode, and password."
            ) from exc

    def _open_client(self):
        if self._imap_factory:
            client = self._imap_factory()
        elif self.security == "starttls":
            client = imaplib.IMAP4(self.host, self.port)
        else:
            client = imaplib.IMAP4_SSL(self.host, self.port)
        if self.security == "starttls":
            starttls = getattr(client, "starttls", None)
            if callable(starttls):
                starttls()
        # imaplib.readline uses the module-level _MAXLINE (1,000,000 bytes).
        # Bounded SEARCH windows stay well below that; this is a safety net
        # for a sender wipe whose UID list is still large.
        try:
            imaplib._MAXLINE = max(int(getattr(imaplib, "_MAXLINE", 1000000)), 8_000_000)
        except Exception:
            pass
        try:
            client._MAXLINE = imaplib._MAXLINE  # type: ignore[attr-defined]
        except Exception:
            pass
        return client

    def _login_client(self, client) -> None:
        typ, _ = client.login(self.username, self._password)
        if typ != "OK":
            raise BackendError("IMAP login failed. Check the username and password.")

    def disconnect(self, closing: bool = True) -> None:
        if closing:
            self._closing = True
        acquired = self._conn_lock.acquire(timeout=0.5)
        client = self._imap
        if not acquired and client is not None:
            try:
                client.shutdown()
            except Exception:
                pass
            acquired = self._conn_lock.acquire(timeout=2.0)
        try:
            if acquired:
                self._connection_users += 1
            self._disconnect_locked()
        finally:
            if acquired:
                self._connection_users = max(0, self._connection_users - 1)
                self._conn_lock.release()

    def _disconnect_locked(self) -> None:
        client = self._imap
        self._imap = None
        self._selected = None
        self._uid_cache.clear()
        self._sender_uid_cache.clear()
        self._session_wanted = False
        if client is None:
            return
        try:
            client.logout()
        except Exception:
            try:
                client.shutdown()
            except Exception:
                pass

    def is_connected(self) -> bool:
        return self._imap is not None

    def account_key(self) -> str:
        return f"imap:{self.host.lower()}:{self.username.lower()}"

    def account_label(self) -> str:
        return f"{self.username} @ {self.host}"

    def _client(self):
        self._ensure_session()
        if self._imap is None:
            raise BackendError("Not connected to the IMAP server.")
        return self._imap

    def _ensure_session(self) -> None:
        """Reconnect when the socket dropped. Subclasses refresh OAuth first."""
        if self._closing:
            raise BackendError("The mailbox connection is closing.")
        if self._imap is not None:
            return
        if not self._session_wanted:
            raise BackendError("Not connected to the IMAP server.")
        self._reconnect()

    def _reconnect(self) -> None:
        if self._closing:
            raise BackendError("The mailbox connection is closing.")
        mailbox = self._selected
        folders = dict(self._folder_names)
        trash = self._trash_name
        client_old = self._imap
        self._imap = None
        if client_old is not None:
            try:
                client_old.logout()
            except Exception:
                try:
                    client_old.shutdown()
                except Exception:
                    pass
        client = self._open_client()
        self._login_client(client)
        self._imap = client
        self._session_wanted = True
        self._load_capabilities()
        self._folder_names = folders
        self._trash_name = trash
        self._uid_cache.clear()
        self._sender_uid_cache.clear()
        if not self._folder_names:
            self._discover_folders()
        if mailbox:
            self._select(mailbox)

    def _is_disconnect_error(self, exc: BaseException) -> bool:
        if isinstance(exc, (imaplib.IMAP4.abort, OSError, EOFError, BrokenPipeError)):
            return True
        text = str(exc).lower()
        needles = (
            "eof",
            "socket error",
            "connection reset",
            "broken pipe",
            "timed out",
            "session expired",
            "please re-authenticate",
            "authenticationfailed",
            "invalid credentials",
        )
        return any(needle in text for needle in needles)

    def _with_reconnect(self, action: Callable[[], object]):
        if self._closing:
            raise BackendError("The mailbox connection is closing.")
        try:
            return action()
        except Exception as exc:
            if self._closing or not self._is_disconnect_error(exc):
                raise
            self._imap = None
            self._session_wanted = True
            self._reconnect()
            return action()

    def _load_capabilities(self) -> None:
        client = self._client()
        caps: set[str] = set()
        try:
            typ, data = client.capability()
            if typ == "OK" and data and data[0]:
                raw = data[0]
                text = raw.decode("ascii", errors="ignore") if isinstance(raw, bytes) else str(raw)
                caps = {token.upper() for token in text.replace("CAPABILITY", "").split()}
        except Exception:
            caps = set()
        self._capabilities = caps

    def _has_capability(self, name: str) -> bool:
        return name.upper() in self._capabilities

    def _list_mailboxes(self) -> list[object]:
        client = self._client()
        listing: list[object] = []
        attempts = []
        # RFC 6154 SPECIAL-USE, then ordinary LIST / Gmail XLIST.
        if hasattr(client, "list"):
            attempts.append(lambda: client.list('""', "*"))
        if hasattr(client, "xlist"):
            attempts.append(lambda: client.xlist('""', "*"))  # type: ignore[attr-defined]
        attempts.append(lambda: client.list())
        for attempt in attempts:
            try:
                typ, data = attempt()
            except Exception:
                continue
            if typ == "OK" and data:
                listing = list(data)
                break
        return listing

    def _discover_folders(self) -> None:
        found = discover_special_folders(
            self._list_mailboxes(),
            spam_override=self.spam_folder_override,
            trash_override=self.trash_folder_override,
        )
        self._folder_names = {FolderId.SPAM: found["spam"], FolderId.INBOX: found["inbox"]}
        self._trash_name = found["trash"]

    def folder_name(self, folder: FolderId) -> str:
        with self._hold_connection():
            if folder not in self._folder_names:
                self._discover_folders()
            return self._folder_names[folder]

    def connection_busy(self) -> bool:
        # RLock.locked() exists only on Python 3.14+. A user-count works on 3.10+.
        return self._connection_users > 0

    def _select(self, mailbox: str) -> int:
        def _do_select():
            client = self._client()
            typ, data = client.select(
                f'"{mailbox}"' if " " in mailbox or "/" in mailbox or "." in mailbox else mailbox
            )
            if typ != "OK":
                typ, data = client.select(f'"{mailbox}"')
            if typ != "OK":
                raise BackendError(f"Could not open IMAP folder {mailbox}.")
            self._selected = mailbox
            self._uidvalidity[mailbox] = self._read_uidvalidity(client, mailbox)
            expected = self._uidvalidity_checks.get(mailbox, "")
            if expected:
                self._assert_uidvalidity(mailbox, expected)
            try:
                return int(data[0])
            except (TypeError, ValueError, IndexError):
                return 0

        return int(self._with_reconnect(_do_select) or 0)

    def _read_uidvalidity(self, client, mailbox: str) -> str:
        untagged = getattr(client, "untagged_responses", None) or {}
        values = untagged.get("UIDVALIDITY") or untagged.get(b"UIDVALIDITY") or []
        if values:
            raw = values[-1]
            text = raw.decode("ascii", errors="ignore") if isinstance(raw, bytes) else str(raw)
            digits = "".join(ch for ch in text if ch.isdigit())
            if digits:
                return digits
        status = getattr(client, "status", None)
        if callable(status):
            quoted = f'"{mailbox}"' if " " in mailbox or "/" in mailbox or "." in mailbox else mailbox
            try:
                typ, data = status(quoted, "(UIDVALIDITY)")
            except Exception:
                typ, data = "NO", None
            if typ == "OK" and data and data[0]:
                raw = data[0]
                text = raw.decode("ascii", errors="ignore") if isinstance(raw, bytes) else str(raw)
                match = re.search(r"UIDVALIDITY\s+(\d+)", text, re.IGNORECASE)
                if match:
                    return match.group(1)
        return ""

    def _status_uidvalidity(self, mailbox: str) -> str:
        client = self._client()
        status = getattr(client, "status", None)
        if not callable(status):
            return ""
        quoted = f'"{mailbox}"' if " " in mailbox or "/" in mailbox or "." in mailbox else mailbox
        try:
            typ, data = status(quoted, "(UIDVALIDITY)")
        except Exception:
            return ""
        if typ != "OK" or not data or not data[0]:
            return ""
        raw = data[0]
        text = raw.decode("ascii", errors="ignore") if isinstance(raw, bytes) else str(raw)
        match = re.search(r"UIDVALIDITY\s+(\d+)", text, re.IGNORECASE)
        return match.group(1) if match else ""

    def _uidvalidity_now(self, mailbox: str) -> str:
        """Read UIDVALIDITY without an extra SELECT when the folder is already open."""
        if self._selected == mailbox:
            live = self._status_uidvalidity(mailbox)
            if live:
                self._uidvalidity[mailbox] = live
                expected = self._uidvalidity_checks.get(mailbox, "")
                if expected:
                    self._assert_uidvalidity(mailbox, expected)
                return live
        self._select(mailbox)
        return self._uidvalidity.get(mailbox, "")

    @_with_connection_lock
    def folder_uidvalidity(self, folder: FolderId) -> str:
        mailbox = self.folder_name(folder)
        # STATUS is enough when this folder is already selected. Otherwise SELECT
        # so a UIDVALIDITY change is visible before delete.
        return self._uidvalidity_now(mailbox)

    def clear_sender_uid_cache(self) -> None:
        self._sender_uid_cache.clear()

    @_with_connection_lock
    def fetch_headers_for_uids(self, folder: FolderId, msg_ids: Sequence[str]) -> list[SpamMessage]:
        """Fetch From/Subject/Date/size for specific UIDs. Raises on failure."""
        mailbox = self.folder_name(folder)
        self._select(mailbox)
        started = self._uidvalidity.get(mailbox, "")
        uids = [int(item) for item in msg_ids if str(item).isdigit()]
        messages: list[SpamMessage] = []
        for start in range(0, len(uids), FETCH_CHUNK):
            messages.extend(self._fetch_headers(uids[start : start + FETCH_CHUNK]))
        live = self._uidvalidity_now(mailbox)
        if started and live != started:
            raise BackendError(
                "The folder's UIDVALIDITY changed while checking cached headers."
            )
        return messages

    @_with_connection_lock
    def search_uids_in_range(self, folder: FolderId, low: int, high: int) -> set[int]:
        """Return UIDs the server lists in a bounded range. Raises if the reply is unreadable."""
        mailbox = self.folder_name(folder)
        self._select(mailbox)
        started = self._uidvalidity.get(mailbox, "")
        criteria = f"UID {int(low)}:{int(high)}"

        def _do_search():
            client = self._client()
            typ, data = client.uid("SEARCH", None, criteria)
            if typ != "OK" or data is None:
                raise BackendError("IMAP UID SEARCH failed.")
            if not data:
                raise BackendError("IMAP UID SEARCH returned an unreadable response.")
            raw = data[0]
            if raw is None:
                return set()
            try:
                text = raw.decode("ascii") if isinstance(raw, bytes) else str(raw)
            except UnicodeDecodeError as exc:
                raise BackendError("IMAP UID SEARCH returned an unreadable response.") from exc
            found: set[int] = set()
            for token in text.split():
                if not token.isdigit():
                    raise BackendError("IMAP UID SEARCH returned an unreadable response.")
                found.add(int(token))
            return found

        found = set(self._with_reconnect(_do_search) or [])
        live = self._uidvalidity_now(mailbox)
        if started and live != started:
            raise BackendError(
                "The folder's UIDVALIDITY changed during the missing-mail check."
            )
        return found

    @_with_connection_lock
    def existing_uids(self, folder: FolderId, msg_ids: Sequence[str]) -> set[str]:
        """Return UIDs the server confirms still exist. Raises on fetch failure."""
        mailbox = self.folder_name(folder)
        self._select(mailbox)
        wanted = [int(item) for item in msg_ids if str(item).isdigit()]
        found: set[str] = set()
        for start in range(0, len(wanted), FETCH_CHUNK):
            chunk = wanted[start : start + FETCH_CHUNK]
            if not chunk:
                continue
            uid_set = compact_uid_set(chunk)

            def _do_fetch(uid_set=uid_set):
                client = self._client()
                typ, data = client.uid("FETCH", uid_set, "(UID)")
                if typ != "OK" or data is None:
                    raise BackendError("IMAP UID existence check failed.")
                return data

            data = self._with_reconnect(_do_fetch)
            for item in data or []:
                blob = b""
                if isinstance(item, tuple):
                    blob = _as_bytes(item[0])
                elif isinstance(item, bytes):
                    blob = item
                match = _UID_RE.search(blob)
                if match:
                    found.add(match.group(1).decode("ascii"))
        return found

    def _uid_search(self, criteria: str) -> list[int]:
        def _do_search():
            client = self._client()
            typ, data = client.uid("SEARCH", None, criteria)
            if typ != "OK" or data is None:
                raise BackendError("IMAP UID SEARCH failed.")
            if not data or data[0] is None:
                return []
            raw = data[0]
            try:
                text = raw.decode("ascii") if isinstance(raw, bytes) else str(raw)
            except UnicodeDecodeError as exc:
                raise BackendError("IMAP UID SEARCH returned an unreadable response.") from exc
            found: list[int] = []
            for token in text.split():
                if not token.isdigit():
                    raise BackendError("IMAP UID SEARCH returned an unreadable response.")
                found.append(int(token))
            return found

        return list(self._with_reconnect(_do_search) or [])

    def _uid_search_from(self, sender_email: str) -> list[int]:
        """SEARCH FROM, using a UTF-8 literal when the address is not ASCII."""
        address = (sender_email or "").strip()
        if address.isascii():
            return self._uid_search(imap_from_search(address))
        return self._uid_search_from_literal(address)

    def _uid_search_from_literal(self, address: str) -> list[int]:

        def _do_search():
            client = self._client()
            try:
                client.literal = address.encode("utf-8")
                typ, data = client.uid("SEARCH", "CHARSET", "UTF-8", "FROM")
            except UnicodeEncodeError as exc:
                raise BackendError(
                    "This IMAP server cannot search for that internationalized sender. "
                    "Delete only the already loaded messages from that sender."
                ) from exc
            except Exception as exc:
                if self._is_disconnect_error(exc):
                    raise
                raise BackendError(
                    "This IMAP server cannot search for that internationalized sender. "
                    "Delete only the already loaded messages from that sender."
                ) from exc
            if typ != "OK" or data is None:
                raise BackendError(
                    "This IMAP server cannot search for that internationalized sender. "
                    "Delete only the already loaded messages from that sender."
                )
            if not data or data[0] is None:
                return []
            raw = data[0]
            try:
                text = raw.decode("ascii") if isinstance(raw, bytes) else str(raw)
            except UnicodeDecodeError as exc:
                raise BackendError("IMAP UID SEARCH returned an unreadable response.") from exc
            found: list[int] = []
            for token in text.split():
                if not token.isdigit():
                    raise BackendError("IMAP UID SEARCH returned an unreadable response.")
                found.append(int(token))
            return found

        return list(self._with_reconnect(_do_search) or [])

    def _cached_uids(self, mailbox: str, criteria: str) -> list[int]:
        key = f"{mailbox}|{criteria}"
        cached = self._uid_cache.get(key)
        if cached is not None:
            return list(cached)
        found = self._uid_search(criteria)
        self._uid_cache[key] = list(found)
        return found

    def _uid_window(
        self,
        low: int,
        high: int,
        page_size: int,
        *,
        reverse: bool,
    ) -> tuple[list[int], bool]:
        """Collect up to ``page_size`` UIDs from a bounded numeric range.

        The window walks toward older or newer mail without asking the server
        for every remaining UID in the folder.
        """
        if high < low or page_size <= 0:
            return [], True
        span = max(int(page_size), 1)
        collected: list[int] = []
        reached_end = False
        cursor_low, cursor_high = int(low), int(high)
        while cursor_low <= cursor_high and len(collected) < page_size:
            if reverse:
                window_low = max(cursor_low, cursor_high - span + 1)
                window_high = cursor_high
            else:
                window_low = cursor_low
                window_high = min(cursor_high, cursor_low + span - 1)
            found = [
                uid
                for uid in self._uid_search(f"UID {window_low}:{window_high}")
                if window_low <= uid <= window_high
            ]
            found.sort(reverse=reverse)
            collected.extend(found)
            if reverse:
                if window_low <= cursor_low:
                    reached_end = True
                    break
                cursor_high = window_low - 1
            else:
                if window_high >= cursor_high:
                    reached_end = True
                    break
                cursor_low = window_high + 1
            if len(found) < max(1, page_size // 2):
                span = min(span * 2, IMAP_UID_SEARCH_SPAN_MAX)
        window = collected[:page_size]
        complete = reached_end and len(collected) <= page_size
        return window, complete

    def _uidnext(self, mailbox: str) -> Optional[int]:
        def _do_status():
            client = self._client()
            status = getattr(client, "status", None)
            if not callable(status):
                return None
            quoted = f'"{mailbox}"' if " " in mailbox or "/" in mailbox or "." in mailbox else mailbox
            typ, data = status(quoted, "(UIDNEXT)")
            if typ != "OK" or not data or not data[0]:
                typ, data = status(f'"{mailbox}"', "(UIDNEXT)")
            if typ != "OK" or not data or not data[0]:
                return None
            raw = data[0]
            text = raw.decode("ascii", errors="ignore") if isinstance(raw, bytes) else str(raw)
            match = re.search(r"UIDNEXT\s+(\d+)", text, re.IGNORECASE)
            return int(match.group(1)) if match else None

        try:
            value = self._with_reconnect(_do_status)
        except Exception:
            return None
        return int(value) if value else None

    def _highest_uid(self, total: int, mailbox: Optional[str] = None) -> Optional[int]:
        if total <= 0:
            return None

        def _do_fetch():
            client = self._client()
            fetch = getattr(client, "fetch", None)
            if not callable(fetch):
                return None
            typ, data = fetch(str(int(total)), "(UID)")
            if typ != "OK" or not data:
                return None
            for item in data:
                blob = b""
                if isinstance(item, tuple):
                    blob = _as_bytes(item[0])
                elif isinstance(item, bytes):
                    blob = item
                match = _UID_RE.search(blob)
                if match:
                    return int(match.group(1))
            return None

        try:
            found = self._with_reconnect(_do_fetch)
            if found:
                return int(found)
        except Exception:
            found = None
        if mailbox:
            uidnext = self._uidnext(mailbox)
            if uidnext and uidnext > 1:
                return uidnext - 1
        return None

    @_with_connection_lock
    def fetch_page(
        self,
        folder: FolderId,
        page_size: int,
        cursor: Optional[PageCursor] = None,
        progress: Optional[ProgressCallback] = None,
        cancelled: Optional[CancelCallback] = None,
        newer_than_uid: Optional[str] = None,
        skip_ids: Optional[set[str]] = None,
        on_messages: Optional[Callable[[Sequence[SpamMessage]], None]] = None,
    ) -> PageResult:
        mailbox = self.folder_name(folder)
        total = self._select(mailbox)
        started_validity = self._uidvalidity.get(mailbox, "")
        page_size = max(1, int(page_size))
        # Copy so a live cache id-set can grow as chunks are saved without
        # making later steps of this page think those UIDs were already skipped.
        cached_ids = set(skip_ids or [])

        window: list[int] = []
        complete = False
        used_sequence_fetch = False
        sequence_messages: list[SpamMessage] = []
        cancelled_now = False

        if newer_than_uid and str(newer_than_uid).isdigit():
            highest = self._highest_uid(total, mailbox)
            if highest is None:
                # FETCH/UIDNEXT failed. Take the lowest new UIDs, not the newest.
                found = [
                    uid
                    for uid in self._uid_search(f"UID {int(newer_than_uid) + 1}:*")
                    if uid > int(newer_than_uid)
                ]
                found.sort()
                window = found[:page_size]
            elif highest <= int(newer_than_uid):
                window = []
            else:
                # Fetch new mail oldest-first so a cancel cannot skip lower UIDs.
                window, _exhausted = self._uid_window(
                    int(newer_than_uid) + 1,
                    highest,
                    page_size,
                    reverse=False,
                )
            complete = True
        elif cursor and cursor.oldest_uid and str(cursor.oldest_uid).isdigit():
            window, complete = self._uid_window(
                1,
                int(cursor.oldest_uid) - 1,
                page_size,
                reverse=True,
            )
        elif total > 0:
            # Newest page: FETCH the last N sequence numbers in bounded chunks.
            # Avoids enumerating every UID and avoids one huge FETCH of N headers.
            start_seq = max(1, total - page_size + 1)
            try:
                seq_end = total
                loaded_so_far = 0
                while seq_end >= start_seq:
                    if cancelled and cancelled():
                        cancelled_now = True
                        complete = False
                        break
                    seq_start = max(start_seq, seq_end - FETCH_CHUNK + 1)
                    chunk_messages = self._fetch_headers_by_sequence(seq_start, seq_end)
                    chunk_messages.sort(key=lambda item: int(item.msg_id), reverse=True)
                    sequence_messages.extend(chunk_messages)
                    fresh = [item for item in chunk_messages if item.msg_id not in cached_ids]
                    if on_messages and fresh:
                        on_messages(fresh)
                    loaded_so_far += len(chunk_messages)
                    if progress:
                        progress(
                            f"Loaded {loaded_so_far} / {page_size}...",
                            loaded_so_far,
                            total or page_size,
                        )
                    seq_end = seq_start - 1
                sequence_messages.sort(key=lambda item: int(item.msg_id), reverse=True)
                window = [int(item.msg_id) for item in sequence_messages]
                used_sequence_fetch = True
                complete = (total <= page_size) and not cancelled_now
            except Exception:
                used_sequence_fetch = False
                sequence_messages = []
        initial_load = not newer_than_uid and not (
            cursor and cursor.oldest_uid and str(cursor.oldest_uid).isdigit()
        )
        if not window and not used_sequence_fetch and initial_load:
            highest = self._highest_uid(total, mailbox)
            if highest:
                window, complete = self._uid_window(1, highest, page_size, reverse=True)
            else:
                uids = self._cached_uids(mailbox, "ALL")
                uids.sort(reverse=True)
                window = uids[:page_size]
                complete = len(uids) <= page_size
        elif not window and not used_sequence_fetch:
            # An empty new-mail or older-mail window is a finished empty page,
            # not a reason to reload the newest messages from the top.
            complete = True

        messages: list[SpamMessage] = []
        fetched_uids: list[int] = []
        by_uid = {int(item.msg_id): item for item in sequence_messages}
        if used_sequence_fetch and sequence_messages:
            # Sequence FETCH already retrieved these UIDs, including a cancel
            # after the first 400-header chunk.
            fetched_uids = [int(item.msg_id) for item in sequence_messages]
            messages = [item for item in sequence_messages if item.msg_id not in cached_ids]

        for start in range(0, 0 if used_sequence_fetch else len(window), FETCH_CHUNK):
            if cancelled and cancelled():
                cancelled_now = True
                complete = False
                break
            chunk = window[start : start + FETCH_CHUNK]
            need = [uid for uid in chunk if str(uid) not in cached_ids]
            loaded_chunk: list[SpamMessage] = []
            if used_sequence_fetch:
                loaded_chunk = [by_uid[uid] for uid in need if uid in by_uid]
            elif need:
                loaded_chunk = self._fetch_headers(need)
            # Keep newest-first order matching the window.
            loaded_map = {int(item.msg_id): item for item in loaded_chunk}
            ordered = [loaded_map[uid] for uid in chunk if uid in loaded_map]
            messages.extend(ordered)
            fetched_uids.extend(chunk)
            if on_messages and ordered and not used_sequence_fetch:
                on_messages(ordered)
            if progress and not used_sequence_fetch:
                progress(
                    f"Loaded {len(fetched_uids)} / {len(window)}...",
                    len(fetched_uids),
                    total or len(window),
                )

        if cancelled_now:
            complete = False

        newest = None
        if newer_than_uid:
            # Advance only through the fetched prefix of the ascending window.
            fetched_set = set(fetched_uids)
            prefix: list[int] = []
            for uid in window:
                if uid in fetched_set:
                    prefix.append(uid)
                else:
                    break
            if prefix:
                newest = str(prefix[-1])
            elif cursor:
                newest = cursor.newest_uid
            if cursor and cursor.newest_uid and newest:
                try:
                    newest = str(max(int(newest), int(cursor.newest_uid)))
                except ValueError:
                    pass
        elif cursor and cursor.newest_uid:
            newest = cursor.newest_uid
        elif window:
            newest = str(max(window))
        elif fetched_uids:
            newest = str(max(fetched_uids))

        if newer_than_uid:
            next_oldest = cursor.oldest_uid if cursor else None
        elif fetched_uids:
            next_oldest = str(min(fetched_uids))
        elif sequence_messages:
            next_oldest = str(min(int(item.msg_id) for item in sequence_messages))
        else:
            next_oldest = cursor.oldest_uid if cursor else None

        live_validity = self._uidvalidity_now(mailbox)
        if started_validity and live_validity != started_validity:
            raise BackendError(
                "The folder's UIDVALIDITY changed during loading. Refresh and try again."
            )

        return PageResult(
            messages=messages,
            cursor=PageCursor(
                oldest_uid=next_oldest,
                newest_uid=newest or (cursor.newest_uid if cursor else None),
                complete=complete and not cancelled_now,
            ),
            estimated_total=total,
            fetched_count=len(messages),
        )

    def _header_fetch_specs(self) -> list[str]:
        # Listing only needs size + From/Subject/Date. BODY.PEEK leaves \\Seen unchanged.
        return ["(UID RFC822.SIZE BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])"]

    def _fetch_headers_by_sequence(self, start_seq: int, end_seq: int) -> list[SpamMessage]:
        def _do_fetch():
            client = self._client()
            spec = self._header_fetch_specs()[0]
            fetch = getattr(client, "fetch", None)
            if not callable(fetch):
                raise BackendError("IMAP FETCH by sequence number is not available.")
            typ, data = fetch(f"{int(start_seq)}:{int(end_seq)}", spec)
            if typ != "OK" or not data:
                raise BackendError("IMAP FETCH for message headers failed.")
            return self._parse_header_fetch(data)

        return list(self._with_reconnect(_do_fetch) or [])

    def _fetch_headers(self, uids: Sequence[int]) -> list[SpamMessage]:
        if not uids:
            return []
        uid_set = compact_uid_set(uids)

        def _do_fetch():
            client = self._client()
            data = None
            typ = "NO"
            for spec in self._header_fetch_specs():
                try:
                    typ, data = client.uid("FETCH", uid_set, spec)
                except Exception as exc:
                    if self._is_disconnect_error(exc):
                        raise
                    typ, data = "NO", None
                if typ == "OK" and data:
                    break
            if typ != "OK" or not data:
                raise BackendError("IMAP FETCH for message headers failed.")
            return self._parse_header_fetch(data)

        return list(self._with_reconnect(_do_fetch) or [])

    def _parse_header_fetch(self, data: Sequence[object]) -> list[SpamMessage]:
        messages: list[SpamMessage] = []
        pending_meta = b""
        for item in data:
            if isinstance(item, tuple) and len(item) >= 2:
                meta = _as_bytes(item[0])
                header_bytes = _as_bytes(item[1]) if item[1] is not None else b""
            elif isinstance(item, bytes):
                pending_meta += item
                continue
            else:
                continue
            blob = pending_meta + meta
            pending_meta = b""
            uid_match = _UID_RE.search(blob)
            if not uid_match:
                continue
            uid = uid_match.group(1).decode("ascii")
            size_match = _SIZE_RE.search(blob)
            size_bytes = int(size_match.group(1)) if size_match else 0
            headers = parse_header_bytes(header_bytes)
            display, sender = parse_from_header(headers["from"])
            date_val, date_raw = parse_date_header(headers["date"])
            subject = decode_mime_header(headers["subject"])
            messages.append(
                SpamMessage(
                    msg_id=uid,
                    sender_email=sender,
                    display_name=display,
                    subject=subject,
                    date=date_val,
                    date_raw=date_raw,
                    from_raw=headers["from"],
                    size_bytes=size_bytes,
                )
            )
        return messages

    @_with_connection_lock
    def get_message_body(self, folder: FolderId, msg_id: str) -> str:
        mailbox = self.folder_name(folder)
        self._select(mailbox)
        client = self._client()
        typ, data = client.uid("FETCH", str(msg_id), "(BODY.PEEK[])")
        if typ != "OK" or not data:
            raise BackendError("Could not load the message body.")
        raw = b""
        for item in data:
            if isinstance(item, tuple) and len(item) >= 2 and item[1]:
                raw = _as_bytes(item[1])
                break
        if not raw:
            return ""
        text = extract_plain_text(raw)
        return text or snippet_from_text(raw.decode("utf-8", errors="replace"))

    def _from_matches_query(self, message: SpamMessage, query: str) -> bool:
        needle = (query or "").strip().casefold()
        if not needle:
            return False
        haystack = " ".join(
            [
                message.sender_email or "",
                message.display_name or "",
                message.from_raw or "",
            ]
        ).casefold()
        return needle in haystack

    def _search_from_candidates(self, query: str) -> list[int]:
        """Candidate UIDs for a sender address or display name."""
        text = (query or "").strip()
        if not text:
            return []
        if self.is_gmail_account() and self._has_capability("X-GM-EXT-1"):
            try:
                return self._uid_search(imap_xgm_raw_from_search(text))
            except Exception as exc:
                if self._is_disconnect_error(exc):
                    raise
                # Fall back to IMAP FROM when Gmail raw search is unavailable.
        return self._uid_search_from(text)

    @_with_connection_lock
    def search_from_query(
        self,
        folder: FolderId,
        query: str,
        progress: Optional[ProgressCallback] = None,
        cancelled: Optional[CancelCallback] = None,
        on_messages: Optional[Callable[[Sequence[SpamMessage]], None]] = None,
        skip_ids: Optional[set[str]] = None,
    ) -> list[SpamMessage]:
        mailbox = self.folder_name(folder)
        self._select(mailbox)
        started_validity = self._uidvalidity.get(mailbox, "")
        text = (query or "").strip()
        if not text:
            return []
        candidates = self._search_from_candidates(text)
        cached = set(skip_ids or [])
        matched: list[SpamMessage] = []
        fetched_count = 0
        total = len(candidates)
        for start in range(0, len(candidates), FETCH_CHUNK):
            if cancelled and cancelled():
                break
            chunk = list(candidates[start : start + FETCH_CHUNK])
            loaded = self._fetch_headers(chunk)
            fetched_count += len(chunk)
            kept = [item for item in loaded if self._from_matches_query(item, text)]
            matched.extend(kept)
            fresh = [item for item in kept if item.msg_id not in cached]
            if on_messages and fresh:
                on_messages(fresh)
            if progress:
                progress(
                    f"Loaded {fetched_count} / {total}...",
                    fetched_count,
                    total or fetched_count,
                )
        live_validity = self._uidvalidity_now(mailbox)
        if started_validity and live_validity != started_validity:
            raise BackendError(
                "The folder's UIDVALIDITY changed during sender search. Refresh and try again."
            )
        return matched

    @_with_connection_lock
    def search_sender_ids(
        self,
        folder: FolderId,
        sender_email: str,
        page_size: int = 500,
        cursor: Optional[PageCursor] = None,
        cancelled: Optional[CancelCallback] = None,
    ) -> IdPage:
        mailbox = self.folder_name(folder)
        self._select(mailbox)
        started_validity = self._uidvalidity.get(mailbox, "")
        cache_key = (mailbox, (sender_email or "").strip().lower())
        cached = self._sender_uid_cache.get(cache_key)
        on_messages = getattr(self, "_sender_header_sink", None)
        if cached is None:
            candidates = self._uid_search_from(sender_email)
            cached, complete_scan = self._uids_with_exact_sender(
                candidates, sender_email, cancelled=cancelled, on_messages=on_messages
            )
            cached.sort(reverse=True)
            if complete_scan:
                self._sender_uid_cache[cache_key] = list(cached)
        live_validity = self._uidvalidity_now(mailbox)
        if started_validity and live_validity != started_validity:
            raise BackendError(
                "The folder's UIDVALIDITY changed during sender search. Refresh and try again."
            )
        uids = list(cached)
        offset = cursor.offset if cursor else 0
        page_size = max(1, int(page_size))
        window = [] if cancelled and cancelled() else uids[offset : offset + page_size]
        next_offset = offset + len(window)
        return IdPage(
            ids=[str(uid) for uid in window],
            cursor=PageCursor(offset=next_offset, complete=next_offset >= len(uids)),
            estimated_total=len(uids),
        )

    def _uids_with_exact_sender(
        self,
        uids: Sequence[int],
        sender_email: str,
        cancelled: Optional[CancelCallback] = None,
        on_messages: Optional[Callable[[Sequence[SpamMessage]], None]] = None,
    ) -> tuple[list[int], bool]:
        """Keep SEARCH hits whose parsed From address exactly matches."""
        wanted = normalize_email(sender_email)
        if not wanted or not uids:
            return [], True
        matched: list[int] = []
        for start in range(0, len(uids), FETCH_CHUNK):
            if cancelled and cancelled():
                return matched, False
            chunk = list(uids[start : start + FETCH_CHUNK])
            fetched = self._fetch_headers(chunk)
            by_uid = {int(item.msg_id): item for item in fetched}
            kept_messages: list[SpamMessage] = []
            for uid in chunk:
                item = by_uid.get(int(uid))
                if item is None:
                    continue
                parsed = normalize_email(item.sender_email)
                if (
                    parsed
                    and parsed == wanted
                    and not is_untrustworthy_address(parsed)
                    and not is_untrustworthy_address(wanted)
                ):
                    matched.append(int(uid))
                    kept_messages.append(item)
            if on_messages and kept_messages:
                on_messages(kept_messages)
        return matched, True

    @_with_connection_lock
    def delete_ids(
        self,
        folder: FolderId,
        msg_ids: Sequence[str],
        mode: DeleteMode,
        progress: Optional[ProgressCallback] = None,
        cancelled: Optional[CancelCallback] = None,
        expected_uidvalidity: str = "",
    ) -> DeleteResult:
        ids = [str(msg_id) for msg_id in dict.fromkeys(msg_ids)]
        result = DeleteResult(requested=len(ids))
        if not ids:
            return result
        mailbox = self.folder_name(folder)
        self._uidvalidity_checks = {}
        expected = str(expected_uidvalidity or "")
        try:
            if expected:
                self._uidvalidity_checks[mailbox] = expected
                self._select(mailbox)
                self._assert_uidvalidity(mailbox, expected)
            trash = (self._trash_name or "").strip()
            if mode is DeleteMode.TRASH and not trash:
                raise BackendError(
                    "No Trash folder was found. Set the Trash folder in Connect / Account, "
                    "or create a Trash mailbox on the server."
                )
            if mode is DeleteMode.PERMANENT and self.is_gmail_account() and not trash:
                raise BackendError(
                    "No Trash folder was found. Set the Trash folder in Connect / Account "
                    "before permanently deleting Gmail messages."
                )
            return self._delete_batches(
                mailbox, trash, ids, mode, progress, cancelled, result
            )
        finally:
            self._uidvalidity_checks = {}

    def _delete_batches(
        self,
        mailbox: str,
        trash: str,
        ids: list[str],
        mode: DeleteMode,
        progress: Optional[ProgressCallback],
        cancelled: Optional[CancelCallback],
        result: DeleteResult,
    ) -> DeleteResult:
        processed = 0
        for batch in chunk_ids(ids, DELETE_BATCH):
            if cancelled and cancelled():
                result.errors.append("Deletion cancelled.")
                break
            try:
                if mode is DeleteMode.TRASH:
                    self._move_to_trash(mailbox, trash, batch)
                    deleted_now = list(batch)
                    moved_now: list[str] = []
                    partial_error = ""
                else:
                    deleted_now, moved_now, partial_error = self._permanent_delete(
                        mailbox, trash, batch
                    )
                result.deleted += len(deleted_now)
                result.deleted_ids.extend(deleted_now)
                if moved_now:
                    result.moved_ids.extend(moved_now)
                if partial_error:
                    result.errors.append(partial_error)
                    break
            except BackendError as exc:
                moved_now = list(getattr(exc, "moved_ids", None) or [])
                if moved_now or "moved to Trash but were not permanently deleted" in str(exc):
                    result.moved_ids.extend(moved_now or batch)
                    result.errors.append(str(exc))
                    break
                if "UIDVALIDITY" in str(exc):
                    result.errors.append(str(exc))
                    break
                result.errors.append(f"Batch starting at {batch[0]} failed: {exc}")
            except Exception as exc:
                result.errors.append(f"Batch starting at {batch[0]} failed: {exc}")
            self._uid_cache.clear()
            self._sender_uid_cache.clear()
            processed += len(batch)
            if progress:
                progress(f"Deleted {min(processed, len(ids))} / {len(ids)}...", processed, len(ids))
        return result

    def _assert_uidvalidity(self, mailbox: str, expected: str) -> None:
        live = self._uidvalidity.get(mailbox, "")
        if not expected or not live or live != expected:
            raise BackendError(
                "The folder's UIDVALIDITY changed or could not be verified. "
                "Refresh the folder before deleting so stale message ids are not used."
            )

    def _uid_store_deleted(self, mailbox: str, uid_set: str) -> None:
        def _do_store():
            if not mailbox:
                raise BackendError("No mailbox was selected for delete.")
            self._select(mailbox)
            client = self._client()
            typ, _ = client.uid("STORE", uid_set, "+FLAGS", r"(\Deleted)")
            if typ != "OK":
                raise BackendError("IMAP STORE \\Deleted failed.")
            if not self._has_capability("UIDPLUS"):
                # Folder-wide EXPUNGE would remove unrelated \\Deleted mail.
                try:
                    client.uid("STORE", uid_set, "-FLAGS", r"(\Deleted)")
                except Exception:
                    pass
                raise BackendError(
                    "This server cannot expunge only the selected messages. "
                    "UIDPLUS is required when MOVE is unavailable."
                )
            typ, _ = client.uid("EXPUNGE", uid_set)
            if typ != "OK":
                try:
                    client.uid("STORE", uid_set, "-FLAGS", r"(\Deleted)")
                except Exception:
                    pass
                raise BackendError("IMAP UID EXPUNGE failed.")

        self._with_reconnect(_do_store)

    def _move_to_trash(self, mailbox: str, trash: str, uids: Sequence[str]) -> None:
        def _do_move():
            # Re-select after any reconnect so a dropped delete cannot run in Trash
            # or another folder by accident.
            self._select(mailbox)
            if not self._has_capability("MOVE") and not self._has_capability("UIDPLUS"):
                raise BackendError(
                    "This server cannot move or expunge only the selected messages. "
                    "MOVE or UIDPLUS is required."
                )
            client = self._client()
            uid_set = ",".join(uids)
            if self._has_capability("MOVE"):
                try:
                    typ, _data = client.uid("MOVE", uid_set, f'"{trash}"')
                    if typ == "OK":
                        return
                except Exception as exc:
                    if self._is_disconnect_error(exc):
                        raise
            # COPY is safe only when the source can later expunge just these UIDs.
            if not self._has_capability("UIDPLUS"):
                raise BackendError(
                    "This server cannot finish a move to Trash without UIDPLUS. "
                    "No messages were copied."
                )
            if not trash:
                raise BackendError(
                    "No Trash folder was found. Set the Trash folder in Connect / Account."
                )
            typ, _data = client.uid("COPY", uid_set, f'"{trash}"')
            if typ != "OK":
                raise BackendError(f"Could not copy messages to {trash}.")
            self._uid_store_deleted(mailbox, uid_set)

        self._with_reconnect(_do_move)

    def _permanent_delete(
        self, mailbox: str, trash: str, uids: Sequence[str]
    ) -> tuple[list[str], list[str], str]:
        if self.is_gmail_account():
            # Gmail IMAP: expunging a label folder often only archives the mail.
            # Move to Trash, then expunge from Trash so All Mail does not keep a copy.
            if not self._has_capability("UIDPLUS"):
                raise BackendError(
                    "Gmail permanent delete needs UIDPLUS to expunge the messages from Trash."
                )
            gm_by_uid = self._gm_msgids(mailbox, uids)
            readable = [uid for uid in uids if uid in gm_by_uid]
            if not readable:
                raise BackendError("Could not read Gmail message ids, so permanent delete stopped.")
            trash_uidnext = self._uidnext(trash)
            if not trash_uidnext:
                raise BackendError("Could not read Trash UIDNEXT, so permanent delete stopped.")
            moved = False
            try:
                self._move_to_trash(mailbox, trash, readable)
                moved = True
                self._select(trash)
                trash_validity = self._uidvalidity.get(trash, "")
                if not trash_validity:
                    raise BackendError("Trash UIDVALIDITY could not be read.")
                # Trash has its own UIDVALIDITY. Do not reuse the source folder's value.
                self._uidvalidity_checks[trash] = trash_validity
                wanted = {gm_by_uid[uid]: uid for uid in readable}
                matches = self._trash_uids_for_gmids(
                    trash, list(wanted), min_uid=trash_uidnext
                )
                found_source = [wanted[gm_id] for _trash_uid, gm_id in matches if gm_id in wanted]
                trash_uids = [trash_uid for trash_uid, gm_id in matches if gm_id in wanted]
                if trash_uids:
                    self._uid_store_deleted(trash, ",".join(trash_uids))
                missing = [uid for uid in readable if uid not in found_source]
                unread = [uid for uid in uids if uid not in gm_by_uid]
                if missing or unread:
                    return (
                        found_source,
                        missing,
                        "Messages were moved to Trash but were not permanently deleted. "
                        "Some remain in Trash."
                        if missing
                        else "Some messages were left in place because their Gmail ids could not be read.",
                    )
            except Exception as exc:
                if moved:
                    raise BackendError(
                        "Messages were moved to Trash but were not permanently deleted. "
                        f"{exc}",
                        moved_ids=readable,
                    ) from exc
                raise
            return list(readable), [], ""
        if not self._has_capability("UIDPLUS"):
            raise BackendError(
                "This server cannot expunge only the selected messages. "
                "UIDPLUS is required when MOVE is unavailable."
            )
        self._select(mailbox)
        self._uid_store_deleted(mailbox, ",".join(uids))
        return list(uids), [], ""

    def _gm_msgids(self, mailbox: str, uids: Sequence[str]) -> dict[str, str]:
        self._select(mailbox)

        def _do_fetch():
            # Re-select after a reconnect so X-GM-MSGID is read from the source folder.
            self._select(mailbox)
            client = self._client()
            typ, data = client.uid("FETCH", ",".join(uids), "(UID X-GM-MSGID)")
            if typ != "OK" or not data:
                return []
            return data

        try:
            data = self._with_reconnect(_do_fetch)
        except Exception as exc:
            if self._is_disconnect_error(exc):
                raise
            return {}
        if not data:
            return {}
        found: dict[str, str] = {}
        for item in data:
            blob = b""
            if isinstance(item, tuple):
                blob = _as_bytes(item[0])
            elif isinstance(item, bytes):
                blob = item
            uid_match = _UID_RE.search(blob)
            gm_match = _MSGID_RE.search(blob)
            if uid_match and gm_match:
                found[uid_match.group(1).decode("ascii")] = gm_match.group(1).decode("ascii")
        return found

    def _trash_uids_for_gmids(
        self, trash: str, gm_ids: Sequence[str], min_uid: int
    ) -> list[tuple[str, str]]:
        """Find Trash UIDs at or above ``min_uid`` whose X-GM-MSGID matches exactly."""
        wanted = {str(item) for item in gm_ids if str(item).isdigit()}
        if not wanted or min_uid < 1:
            return []
        if self._selected != trash:
            self._select(trash)
        trash_uids = [uid for uid in self._uid_search(f"UID {int(min_uid)}:*") if uid >= min_uid]
        matched: list[tuple[str, str]] = []
        for start in range(0, len(trash_uids), FETCH_CHUNK):
            chunk = trash_uids[start : start + FETCH_CHUNK]
            if not chunk:
                continue
            uid_set = compact_uid_set(chunk)

            def _do_fetch(uid_set=uid_set):
                if self._selected != trash:
                    self._select(trash)
                client = self._client()
                typ, data = client.uid("FETCH", uid_set, "(UID X-GM-MSGID)")
                if typ != "OK" or data is None:
                    raise BackendError("IMAP FETCH for Trash message ids failed.")
                return data

            data = self._with_reconnect(_do_fetch)
            for item in data or []:
                blob = b""
                if isinstance(item, tuple):
                    blob = _as_bytes(item[0])
                elif isinstance(item, bytes):
                    blob = item
                uid_match = _UID_RE.search(blob)
                gm_match = _MSGID_RE.search(blob)
                if uid_match and gm_match:
                    gm_id = gm_match.group(1).decode("ascii")
                    if gm_id in wanted:
                        matched.append((uid_match.group(1).decode("ascii"), gm_id))
        return matched


class ImapGmailBackend(ImapBackend):
    """Backwards-compatible Gmail-oriented constructor for ``ImapBackend``."""

    def __init__(
        self,
        email_address: str = "",
        app_password: str = "",
        imap_factory: Optional[Callable[[], object]] = None,
        host: str = IMAP_HOST,
        port: int = IMAP_PORT,
        security: str = "ssl",
        username: Optional[str] = None,
        password: Optional[str] = None,
        spam_folder: Optional[str] = None,
        trash_folder: Optional[str] = None,
    ) -> None:
        super().__init__(
            username=username or email_address,
            password=password or app_password,
            host=host,
            port=port,
            security=security,
            imap_factory=imap_factory,
            spam_folder=spam_folder,
            trash_folder=trash_folder,
        )
