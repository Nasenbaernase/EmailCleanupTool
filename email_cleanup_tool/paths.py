"""User-local paths for the SQLite cache and OAuth token files."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Optional


APP_DIR_NAME = "email-cleanup-tool"


def user_data_dir() -> Path:
    override = os.environ.get("EMAIL_CLEANUP_TOOL_HOME")
    if override:
        path = Path(override).expanduser()
        path.mkdir(parents=True, exist_ok=True)
        return path

    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        path = Path(base) / APP_DIR_NAME
    elif sys.platform == "darwin":
        path = Path.home() / "Library" / "Application Support" / APP_DIR_NAME
    else:
        xdg = os.environ.get("XDG_DATA_HOME")
        path = Path(xdg) / APP_DIR_NAME if xdg else Path.home() / ".local" / "share" / APP_DIR_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def default_cache_path() -> Path:
    override = os.environ.get("EMAIL_CLEANUP_TOOL_CACHE")
    if override:
        path = Path(override).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        return path
    return user_data_dir() / "headers.sqlite"


def default_token_path(credentials_path: Optional[str] = None) -> Path:
    """Legacy Gmail API token path. IMAP Google sign-in does not write this file."""
    if credentials_path:
        cred = Path(credentials_path).expanduser().resolve()
        return cred.with_name("token.json")
    return user_data_dir() / "token.json"


def default_imap_token_path(credentials_path: Optional[str] = None) -> Path:
    """Gmail IMAP XOAUTH2 token (https://mail.google.com/). Never shares token.json."""
    if credentials_path:
        cred = Path(credentials_path).expanduser().resolve()
        return cred.with_name("token-imap.json")
    return user_data_dir() / "token-imap.json"
