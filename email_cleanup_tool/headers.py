"""Safe From/Subject/Date header decoding and sender normalization.

MIME encoded-words are decoded with the stdlib ``email`` package. Addresses
are lowercased so ``Promo@Spammer.com`` and ``promo@spammer.com`` group as
one sender. Size helpers format exact byte counts for the UI.
"""

from __future__ import annotations

from datetime import datetime, timezone
from email.header import decode_header, make_header
from email.utils import parseaddr, parsedate_to_datetime
from typing import Optional


def decode_mime_header(value: Optional[str]) -> str:
    """Decode RFC 2047 encoded-words; never raise on malformed input."""
    if value is None:
        return ""
    text = str(value).strip()
    if not text:
        return ""
    try:
        decoded = str(make_header(decode_header(text)))
        return decoded.strip()
    except Exception:
        # Fall back to a best-effort join of decoded fragments.
        chunks: list[str] = []
        try:
            for fragment, charset in decode_header(text):
                if isinstance(fragment, bytes):
                    encoding = charset or "utf-8"
                    try:
                        chunks.append(fragment.decode(encoding, errors="replace"))
                    except LookupError:
                        chunks.append(fragment.decode("utf-8", errors="replace"))
                else:
                    chunks.append(str(fragment))
            return "".join(chunks).strip()
        except Exception:
            return text


def normalize_email(address: Optional[str]) -> str:
    """Normalize a sender address so equivalent RFC 5322 forms group together.

    Domain names are case-insensitive. A quoted local part such as
    ``"alice.bob"`` is the same mailbox as ``alice.bob``. The app also
    lowercases the local part so mixed-case aliases group together.
    """
    if not address:
        return ""
    cleaned = address.strip().strip("<>").strip()
    if "@" not in cleaned:
        return cleaned.lower()
    local, _, domain = cleaned.rpartition("@")
    local = local.strip()
    if len(local) >= 2 and local[0] == '"' and local[-1] == '"':
        local = local[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    return f"{local.lower()}@{domain.strip().lower()}"


def parse_from_header(from_header: Optional[str]) -> tuple[str, str]:
    """Return (display_name, normalized_email) from a raw From header."""
    decoded = decode_mime_header(from_header)
    display_name, addr = parseaddr(decoded)
    display_name = decode_mime_header(display_name).strip().strip('"')
    email_addr = normalize_email(addr)
    if not email_addr and decoded:
        # parseaddr failed; try to salvage a bare address.
        maybe = normalize_email(decoded)
        if "@" in maybe and " " not in maybe:
            email_addr = maybe
            display_name = ""
        else:
            display_name = display_name or decoded
    if not email_addr:
        email_addr = "(unknown sender)"
    return display_name, email_addr


def parse_date_header(date_header: Optional[str]) -> tuple[Optional[datetime], str]:
    raw = (date_header or "").strip()
    if not raw:
        return None, ""
    try:
        parsed = parsedate_to_datetime(raw)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed, raw
    except (TypeError, ValueError, IndexError, OverflowError):
        return None, raw


def format_display_date(value: Optional[datetime]) -> str:
    if value is None:
        return ""
    try:
        local = value.astimezone()
        return local.strftime("%Y-%m-%d %H:%M")
    except (OSError, OverflowError, ValueError):
        return value.isoformat()


def snippet_from_text(text: str, limit: int = 400) -> str:
    collapsed = " ".join((text or "").split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: limit - 1] + "…"


BYTES_PER_KB = 1024
BYTES_PER_MB = 1024 * 1024


def bytes_to_mb(size_bytes: int) -> float:
    return max(0, int(size_bytes or 0)) / BYTES_PER_MB


def format_size_mb(size_bytes: int) -> str:
    """Sender totals, status bar, and delete confirmation use readable units."""
    value = max(0, int(size_bytes or 0))
    mb = bytes_to_mb(value)
    if value and mb < 0.01:
        return format_message_size(value)
    if value == 0:
        return "0 KB"
    return f"{mb:,.2f} MB"


def format_message_size(size_bytes: int) -> str:
    """Human-friendly size for a single message (KB below 1 MB, otherwise MB)."""
    value = max(0, int(size_bytes or 0))
    if value < BYTES_PER_MB:
        kb = value / BYTES_PER_KB
        return f"{kb:,.1f} KB"
    return f"{value / BYTES_PER_MB:,.2f} MB"
