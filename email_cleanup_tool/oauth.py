"""Desktop OAuth helpers for Gmail IMAP (SASL XOAUTH2).

The IMAP connection stores its token in ``token-imap.json``. An older
``token.json`` from the retired Gmail API mode is left unused: if that file
only grants ``gmail.modify``, the app asks the user to sign in again with
``https://mail.google.com/`` instead of failing.

The Gmail address needed for XOAUTH2 comes from OpenID Connect (ID token or
the userinfo endpoint), not from the Gmail REST API.
"""

from __future__ import annotations

import base64
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Callable, Optional, Sequence
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .paths import default_imap_token_path, default_token_path

SCOPE_MODIFY = "https://www.googleapis.com/auth/gmail.modify"
SCOPE_FULL = "https://mail.google.com/"
SCOPE_OPENID = "openid"
SCOPE_EMAIL = "https://www.googleapis.com/auth/userinfo.email"
IMAP_OAUTH_SCOPES = (SCOPE_FULL, SCOPE_OPENID, SCOPE_EMAIL)
USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
LEGACY_MODIFY_HINT = (
    "A previous Gmail sign-in only allowed the narrower gmail.modify permission. "
    "Sign in again and allow “Read, compose, send, and permanently delete all your "
    "email from Gmail” so the app can use IMAP. The app never sends mail."
)


def xoauth2_bytes(username: str, access_token: str) -> bytes:
    """SASL XOAUTH2 initial client response (raw, not base64).

    imaplib.authenticate base64-encodes the return value, so this must be
    the unencoded ``user=...\\x01auth=Bearer ...\\x01\\x01`` payload.
    """
    user = (username or "").strip()
    token = (access_token or "").strip()
    return f"user={user}\x01auth=Bearer {token}\x01\x01".encode("utf-8")


def granted_scopes(creds: Any) -> set[str]:
    return {str(item) for item in (getattr(creds, "scopes", None) or []) if item}


def scopes_satisfied(creds: Any, required: Sequence[str]) -> bool:
    granted = granted_scopes(creds)
    # A real google-auth Credentials object loaded from token-imap.json reports
    # the scopes saved at sign-in, so a normal restart does not ask again.
    # An object with no recorded scopes cannot prove IMAP access, so fail closed.
    if not granted:
        return False
    if SCOPE_FULL in granted and SCOPE_FULL in set(required):
        # Full-mail is enough for IMAP. Email/openid are requested so we can
        # learn the address; missing them is handled after sign-in.
        return True
    return set(required).issubset(granted)


def recorded_token_scopes(token_path: str | Path) -> set[str]:
    """Return the scopes stored in a token JSON file, without trusting google-auth."""
    path = Path(token_path).expanduser()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return set()
    scopes = payload.get("scopes") or payload.get("scope") or []
    if isinstance(scopes, str):
        scopes = scopes.split()
    return {str(item) for item in scopes if item}


def token_has_full_mail_scope(creds: Any) -> bool:
    granted = granted_scopes(creds)
    if not granted:
        return False
    return SCOPE_FULL in granted


def legacy_modify_token_present(credentials_path: Optional[str] = None) -> bool:
    """True when an old Gmail API token.json is sitting next to credentials."""
    path = default_token_path(credentials_path)
    if not path.is_file():
        return False
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return True
    scopes = payload.get("scopes") or payload.get("scope") or []
    if isinstance(scopes, str):
        scopes = scopes.split()
    granted = {str(item) for item in scopes}
    if SCOPE_FULL in granted:
        return False
    return (not granted) or (SCOPE_MODIFY in granted) or True


def _oauth_ready() -> bool:
    try:
        import google.auth  # noqa: F401
        import google_auth_oauthlib  # noqa: F401
        return True
    except ImportError:
        return False


def load_or_authorize(
    credentials_path: str,
    token_path: str,
    scopes: Sequence[str],
    *,
    prompt: str = "consent",
    credentials_cls: Any = None,
    request_cls: Any = None,
    flow_cls: Any = None,
) -> Any:
    """Return valid Google credentials, refreshing or opening the browser.

    A saved token that lacks ``https://mail.google.com/`` is not treated as a
    hard failure: the Desktop flow runs again so the user can grant IMAP access.
    """
    from .backends.base import BackendError, MissingOAuthDependencies, OAUTH_INSTALL_HINT

    if credentials_cls is None or request_cls is None or flow_cls is None:
        if not _oauth_ready():
            raise MissingOAuthDependencies(OAUTH_INSTALL_HINT)
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow

        credentials_cls = credentials_cls or Credentials
        request_cls = request_cls or Request
        flow_cls = flow_cls or InstalledAppFlow
    cred_file = Path(credentials_path).expanduser()
    if not credentials_path or not cred_file.is_file():
        raise BackendError(
            "Choose a Desktop OAuth credentials.json file. "
            "See docs/GMAIL_OAUTH_SETUP.md for click-by-click setup."
        )

    token_file = Path(token_path).expanduser()
    creds = None
    recorded = recorded_token_scopes(token_file) if token_file.is_file() else set()
    if token_file.is_file() and SCOPE_FULL in recorded:
        try:
            # Do not pass the requested scopes: google-auth would replace the
            # scopes actually saved in the token file.
            creds = credentials_cls.from_authorized_user_file(str(token_file))
        except TypeError:
            creds = credentials_cls.from_authorized_user_file(str(token_file), list(recorded))
        except Exception:
            creds = None
    if creds and not token_has_full_mail_scope(creds):
        creds = None
    if creds and creds.valid and scopes_satisfied(creds, scopes) and not access_token_needs_refresh(creds):
        return creds
    if creds and creds.refresh_token and scopes_satisfied(creds, scopes):
        try:
            creds.refresh(request_cls())
            # Keep the scopes that were recorded at sign-in.
            if recorded:
                try:
                    creds.scopes = list(recorded)
                except Exception:
                    pass
            _write_token(token_file, creds)
            return creds
        except Exception:
            # Testing-mode refresh tokens expire after about 7 days, and users
            # can revoke access. Fall back to a fresh browser sign-in.
            creds = None
    flow = flow_cls.from_client_secrets_file(str(cred_file), list(scopes))
    creds = flow.run_local_server(port=0, prompt=prompt)
    _write_token(token_file, creds)
    return creds


def refresh_credentials(creds: Any, token_path: str, request: Any = None) -> Any:
    """Refresh an access token that is expired or about to expire."""
    from .backends.base import BackendError

    if creds is None:
        raise BackendError("Google sign-in expired. Connect again.")
    if getattr(creds, "valid", False) and not access_token_needs_refresh(creds):
        return creds
    if not getattr(creds, "refresh_token", None):
        raise BackendError("Google sign-in expired. Connect again.")
    if request is None:
        from google.auth.transport.requests import Request

        request = Request()
    try:
        creds.refresh(request)
    except Exception as exc:
        raise BackendError("Google sign-in expired. Connect again.") from exc
    _write_token(Path(token_path).expanduser(), creds)
    return creds


def saved_token_can_reconnect(
    credentials_path: str,
    token_path: Optional[str] = None,
    *,
    credentials_cls: Any = None,
    request_cls: Any = None,
) -> bool:
    """True when Gmail can reconnect without opening a browser.

    A currently valid token is enough. An expired token with a refresh token
    is refreshed here. If refresh fails, the caller should ask the user to
    Connect instead of opening the consent page on startup.
    """
    if not _oauth_ready() and credentials_cls is None:
        return False
    cred_file = Path(credentials_path).expanduser() if credentials_path else None
    if cred_file is None or not cred_file.is_file():
        return False
    token_file = Path(token_path).expanduser() if token_path else default_imap_token_path(credentials_path)
    if not token_file.is_file():
        return False
    recorded = recorded_token_scopes(token_file)
    if SCOPE_FULL not in recorded:
        return False
    if credentials_cls is None or request_cls is None:
        try:
            from google.auth.transport.requests import Request
            from google.oauth2.credentials import Credentials
        except ImportError:
            return False
        credentials_cls = credentials_cls or Credentials
        request_cls = request_cls or Request
    try:
        creds = credentials_cls.from_authorized_user_file(str(token_file))
    except TypeError:
        try:
            creds = credentials_cls.from_authorized_user_file(str(token_file), list(recorded))
        except Exception:
            return False
    except Exception:
        return False
    if not creds or not token_has_full_mail_scope(creds):
        return False
    if getattr(creds, "valid", False) and not access_token_needs_refresh(creds):
        return True
    if not getattr(creds, "refresh_token", None):
        return False
    try:
        creds.refresh(request_cls())
        _write_token(token_file, creds)
        return True
    except Exception:
        return False


def access_token_needs_refresh(creds: Any, skew_seconds: int = 120) -> bool:
    """True when the access token is missing, expired, or about to expire."""
    if creds is None:
        return True
    if not getattr(creds, "valid", False):
        return True
    expiry = getattr(creds, "expiry", None)
    if expiry is None:
        return False
    try:
        from datetime import datetime, timedelta, timezone

        now = datetime.now(timezone.utc)
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=timezone.utc)
        return expiry <= now + timedelta(seconds=max(0, int(skew_seconds)))
    except Exception:
        return not bool(getattr(creds, "valid", False))


def email_from_id_token(id_token: Optional[str]) -> str:
    """Read the email claim from an OpenID Connect ID token payload."""
    raw = (id_token or "").strip()
    if raw.count(".") < 2:
        return ""
    payload_b64 = raw.split(".")[1]
    padded = payload_b64 + "=" * (-len(payload_b64) % 4)
    try:
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
    except Exception:
        return ""
    return str(payload.get("email") or "").strip()


def fetch_google_email(access_token: str, opener: Optional[Callable] = None) -> str:
    """Read the signed-in Google account email from the OpenID userinfo endpoint."""
    from .backends.base import BackendError

    token = (access_token or "").strip()
    if not token:
        raise BackendError("Google sign-in did not return an access token.")
    request = Request(USERINFO_URL, headers={"Authorization": f"Bearer {token}"})
    try:
        handle = opener(request) if opener else urlopen(request, timeout=30)
        with handle as response:
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        raise BackendError(
            "Could not read the Google account email after sign-in. "
            "Connect again and allow access to your email address."
        ) from exc
    except (URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        raise BackendError("Network error reading the Google account email after sign-in.") from exc
    email = str((payload or {}).get("email") or "").strip()
    if not email:
        raise BackendError("Google sign-in succeeded, but no email address was returned.")
    return email


def resolve_gmail_address(
    creds: Any,
    opener: Optional[Callable] = None,
) -> str:
    """Find the Gmail address for XOAUTH2 without calling the Gmail REST API."""
    from .backends.base import BackendError

    email = email_from_id_token(getattr(creds, "id_token", None))
    if email:
        return email
    token = getattr(creds, "token", None) or ""
    email = fetch_google_email(token, opener=opener)
    if not email:
        raise BackendError("Google sign-in succeeded, but no email address was returned.")
    return email


def _write_token(token_file: Path, creds: Any) -> None:
    """Write the token atomically with owner-only permissions where the OS allows."""
    token_file.parent.mkdir(parents=True, exist_ok=True)
    payload = creds.to_json()
    fd, tmp_name = tempfile.mkstemp(
        prefix=token_file.name + ".",
        suffix=".tmp",
        dir=str(token_file.parent),
    )
    try:
        if os.name != "nt":
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            fd = -1
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, str(token_file))
        tmp_name = ""
        legacy_tmp = token_file.with_name(token_file.name + ".tmp")
        if legacy_tmp.exists():
            try:
                legacy_tmp.unlink()
            except OSError:
                pass
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    try:
        os.chmod(token_file, 0o600)
    except OSError:
        pass


__all__ = [
    "IMAP_OAUTH_SCOPES",
    "LEGACY_MODIFY_HINT",
    "SCOPE_EMAIL",
    "SCOPE_FULL",
    "SCOPE_MODIFY",
    "SCOPE_OPENID",
    "access_token_needs_refresh",
    "default_imap_token_path",
    "default_token_path",
    "email_from_id_token",
    "fetch_google_email",
    "legacy_modify_token_present",
    "recorded_token_scopes",
    "load_or_authorize",
    "refresh_credentials",
    "resolve_gmail_address",
    "scopes_satisfied",
    "token_has_full_mail_scope",
    "xoauth2_bytes",
]
