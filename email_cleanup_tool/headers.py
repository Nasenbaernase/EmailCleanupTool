"""Safe From/Subject/Date header decoding and sender normalization.

MIME encoded-words are decoded with the stdlib ``email`` package. Addresses
are lowercased so ``Promo@Spammer.com`` and ``promo@spammer.com`` group as
one sender. Size helpers format exact byte counts for the UI.
"""

from __future__ import annotations

from datetime import datetime, timezone
from email.header import decode_header, make_header
from email.utils import getaddresses, parseaddr, parsedate_to_datetime
from typing import Optional

UNKNOWN_SENDER = "(unknown sender)"
REPLACEMENT_CHAR = "\ufffd"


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


def decode_header_bytes(raw: Optional[bytes]) -> str:
    """Decode raw header bytes without replacing unknown octets.

    UTF-8 is tried first. Latin-1 is the defined fallback so two different
    8-bit addresses cannot collapse onto the same U+FFFD string.
    """
    data = raw or b""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def is_untrustworthy_address(address: Optional[str]) -> bool:
    text = address or ""
    return (not text) or text == UNKNOWN_SENDER or REPLACEMENT_CHAR in text


def is_valid_mailbox(address: Optional[str]) -> bool:
    """True when ``address`` looks like a single local@domain mailbox."""
    text = normalize_email(address)
    if not text or is_untrustworthy_address(text):
        return False
    if text.count("@") != 1 or " " in text or "," in text:
        return False
    local, _, domain = text.partition("@")
    if not local or not domain:
        return False
    if domain.startswith(".") or domain.endswith(".") or ".." in domain:
        return False
    return True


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


def _bracketed_mailbox(raw: str) -> str:
    """Return the last angle-bracket mailbox, ignoring address-like display names."""
    start = raw.find("<")
    end = raw.find(">", start + 1) if start >= 0 else -1
    if start < 0 or end <= start:
        return ""
    normalized = normalize_email(raw[start + 1 : end])
    return normalized if is_valid_mailbox(normalized) else ""


def parse_from_header(from_header: Optional[str]) -> tuple[str, str]:
    """Return (display_name, normalized_email) from a raw From header.

    Address structure is parsed before MIME display-name decoding so an
    encoded-word cannot spoof the mailbox. The first valid address wins.
    Anything without a trustworthy local@domain becomes ``(unknown sender)``.
    """
    raw = (from_header or "").strip()
    if not raw:
        return "", UNKNOWN_SENDER
    chosen_name = ""
    chosen_addr = ""
    # Prefer the bracketed addr-spec. A display name must never choose the sender,
    # including on older Python releases whose getaddresses is not strict.
    bracket = _bracketed_mailbox(raw)
    if bracket:
        chosen_addr = bracket
        chosen_name = raw[: raw.rfind("<")].strip().strip('"')
    else:
        for name, addr in getaddresses([raw]):
            normalized = normalize_email(addr)
            if is_valid_mailbox(normalized):
                chosen_name = name
                chosen_addr = normalized
                break
        if not chosen_addr:
            _ignored, addr = parseaddr(raw)
            normalized = normalize_email(addr or raw)
            if is_valid_mailbox(normalized):
                chosen_addr = normalized
    display_name = decode_mime_header(chosen_name).strip().strip('"')
    if not display_name and not chosen_addr:
        display_name = decode_mime_header(raw)
    if not chosen_addr or is_untrustworthy_address(chosen_addr):
        return display_name, UNKNOWN_SENDER
    return display_name, chosen_addr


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
