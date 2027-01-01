"""Last-used connection settings stored next to the SQLite header cache.

Passwords are never written to this file. Optional OS keyring support can
remember an IMAP password; otherwise the user is asked again.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Optional

from .paths import default_cache_path

SETTINGS_NAME = "last_account.json"
KEYRING_SERVICE = "email-cleanup-tool"


def last_account_path(cache_path: Optional[Path | str] = None) -> Path:
    cache = Path(cache_path) if cache_path else default_cache_path()
    return cache.expanduser().resolve().with_name(SETTINGS_NAME)


def _chmod_private(path: Path) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError:
        # Windows and some redirected LocalAppData folders ignore POSIX modes.
        pass


def save_last_account(data: dict[str, Any], cache_path: Optional[Path | str] = None) -> Path:
    """Write last-account settings with 0600 permissions where the OS supports it."""
    path = last_account_path(cache_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "mode": str(data.get("mode") or "Demo Mode"),
        "folder": str(data.get("folder") or "Inbox"),
        "host": str(data.get("host") or ""),
        "port": int(data.get("port") or 993),
        "security": str(data.get("security") or "ssl"),
        "username": str(data.get("username") or data.get("email") or ""),
        "credentials": str(data.get("credentials") or ""),
        "spam_folder": str(data.get("spam_folder") or ""),
        "trash_folder": str(data.get("trash_folder") or ""),
        "preset": str(data.get("preset") or ""),
        "account_key": str(data.get("account_key") or ""),
        "account_label": str(data.get("account_label") or ""),
    }
    raw = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    try:
        fd = os.open(str(path), flags, 0o600)
    except OSError:
        path.write_text(raw, encoding="utf-8")
        _chmod_private(path)
        return path
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(raw)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise
    _chmod_private(path)
    return path


def load_last_account(cache_path: Optional[Path | str] = None) -> Optional[dict[str, Any]]:
    path = last_account_path(cache_path)
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    payload.pop("password", None)
    payload.pop("app_password", None)
    return payload


def forget_last_account(cache_path: Optional[Path | str] = None) -> None:
    path = last_account_path(cache_path)
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass


def keyring_available() -> bool:
    try:
        import keyring  # noqa: F401
        return True
    except Exception:
        return False


def store_imap_password(account_key: str, password: str) -> bool:
    if not account_key or not password or not keyring_available():
        return False
    try:
        import keyring

        keyring.set_password(KEYRING_SERVICE, account_key, password)
        return True
    except Exception:
        return False


def load_imap_password(account_key: str) -> str:
    if not account_key or not keyring_available():
        return ""
    try:
        import keyring

        return str(keyring.get_password(KEYRING_SERVICE, account_key) or "")
    except Exception:
        return ""


def forget_imap_password(account_key: str) -> None:
    if not account_key or not keyring_available():
        return
    try:
        import keyring

        keyring.delete_password(KEYRING_SERVICE, account_key)
    except Exception:
        pass
