"""Pluggable mailbox backends."""

from .base import (
    BackendError,
    MissingOAuthDependencies,
    SpamBackend,
    oauth_packages_available,
)
from .demo import DemoBackend
from .gmail_imap import GmailImapOAuthBackend
from .imap import ImapBackend, ImapGmailBackend

__all__ = [
    "BackendError",
    "MissingOAuthDependencies",
    "SpamBackend",
    "DemoBackend",
    "GmailImapOAuthBackend",
    "ImapBackend",
    "ImapGmailBackend",
    "oauth_packages_available",
]
