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


def _skip_quoted(text: str, index: int) -> int:
    index += 1
    while index < len(text):
        if text[index] == "\\":
            index += 2
            continue
        if text[index] == '"':
            return index + 1
        index += 1
    return -1


def _skip_comment(text: str, index: int) -> int:
    depth = 0
    while index < len(text):
        if text[index] == "\\":
            index += 2
            continue
        if text[index] == "(":
            depth += 1
        elif text[index] == ")":
            depth -= 1
            if depth == 0:
                return index + 1
        index += 1
    return -1


def _entry_has_bracketed_mailbox(raw: str, start: int) -> bool:
    """True when this comma-separated entry later has a real angle-bracket mailbox."""
    index = start
    length = len(raw)
    while index < length:
        char = raw[index]
        if char == '"':
            nxt = _skip_quoted(raw, index)
            if nxt < 0:
                return False
            index = nxt
            continue
        if char == "(":
            nxt = _skip_comment(raw, index)
            if nxt < 0:
                return False
            index = nxt
            continue
        if char == ",":
            return False
        if char == "<":
            end = raw.find(">", index + 1)
            if end < 0:
                return False
            inner = raw[index + 1 : end]
            if "<" in inner or ">" in inner:
                return False
            return is_valid_mailbox(normalize_email(inner))
        index += 1
    return False


def _mailboxes_from_header(raw: str) -> Optional[list[tuple[str, str]]]:
    """Return (display, mailbox) pairs, ignoring quotes and comments.

    None means the header structure is ambiguous or malformed.
    """
    found: list[tuple[str, str]] = []
    index = 0
    segment_start = 0
    length = len(raw)
    while index < length:
        char = raw[index]
        if char == '"':
            nxt = _skip_quoted(raw, index)
            if nxt < 0:
                return None
            index = nxt
            continue
        if char == "(":
            nxt = _skip_comment(raw, index)
            if nxt < 0:
                return None
            index = nxt
            continue
        if char == "<":
            end = raw.find(">", index + 1)
            if end < 0:
                return None
            inner = raw[index + 1 : end]
            if "<" in inner or ">" in inner:
                return None
            mailbox = normalize_email(inner)
            if not is_valid_mailbox(mailbox):
                return None
            display = raw[segment_start:index].strip().strip('"').strip()
            found.append((display, mailbox))
            index = end + 1
            segment_start = index
            continue
        if char == ",":
            segment = raw[segment_start:index].strip()
            if segment and "<" not in segment:
                bare = _bare_mailbox(segment)
                if bare:
                    # A real bare mailbox before the comma is its own address.
                    found.append(("", bare))
                    segment_start = index + 1
                elif _entry_has_bracketed_mailbox(raw, index + 1):
                    # "ACME, Inc. <news@acme.com>" keeps the comma in the display name.
                    pass
                else:
                    return None
            else:
                segment_start = index + 1
        index += 1
    tail = raw[segment_start:].strip()
    if tail and not found:
        bare = _bare_mailbox(tail)
        if not bare:
            return None
        found.append(("", bare))
    elif tail and "<" not in tail and "(" not in tail:
        bare = _bare_mailbox(tail)
        if bare:
            found.append(("", bare))
    return found


def _bare_mailbox(segment: str) -> str:
    cleaned = segment.strip()
    # Drop comments before judging a bare address.
    out = []
    index = 0
    while index < len(cleaned):
        if cleaned[index] == "(":
            nxt = _skip_comment(cleaned, index)
            if nxt < 0:
                return ""
            index = nxt
            continue
        if cleaned[index] == '"':
            return ""
        out.append(cleaned[index])
        index += 1
    mailbox = normalize_email("".join(out).strip())
    return mailbox if is_valid_mailbox(mailbox) else ""


def parse_from_header(from_header: Optional[str]) -> tuple[str, str]:
    """Return (display_name, normalized_email) from a raw From header.

    Quoted strings and comments are skipped so a display name or comment
    cannot choose the sender. The first real mailbox wins. Malformed or
    ambiguous structure becomes ``(unknown sender)``.
    """
    raw = (from_header or "").strip()
    if not raw:
        return "", UNKNOWN_SENDER
    parsed = _mailboxes_from_header(raw)
    if not parsed:
        return decode_mime_header(raw), UNKNOWN_SENDER
    # Prefer strict getaddresses when this Python provides it, but never let
    # it override a mailbox found outside quotes and comments.
    getter = getattr(__import__("email.utils", fromlist=["getaddresses"]), "getaddresses")
    try:
        strict_pairs = getter([raw], strict=True)
    except TypeError:
        strict_pairs = None
    chosen_name, chosen_addr = parsed[0]
    if strict_pairs:
        strict_addrs = [
            normalize_email(addr)
            for _name, addr in strict_pairs
            if is_valid_mailbox(normalize_email(addr))
        ]
        if strict_addrs and chosen_addr not in strict_addrs and len(parsed) == 1:
            # Strict parsing disagrees with the structural parse.
            return decode_mime_header(chosen_name), UNKNOWN_SENDER
    display_name = decode_mime_header(chosen_name).strip().strip('"')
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
