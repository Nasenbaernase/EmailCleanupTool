"""Backwards-compatible imports for the generic IMAP backend."""

from .imap import (
    IMAP_HOST,
    IMAP_PORT,
    IMAP_PRESETS,
    ImapBackend,
    ImapGmailBackend,
    discover_special_folders,
    parse_list_line,
)

__all__ = [
    "IMAP_HOST",
    "IMAP_PORT",
    "IMAP_PRESETS",
    "ImapBackend",
    "ImapGmailBackend",
    "discover_special_folders",
    "parse_list_line",
]
