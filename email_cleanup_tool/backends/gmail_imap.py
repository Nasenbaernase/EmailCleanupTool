"""Gmail over IMAP authenticated with Google OAuth 2.0 (SASL XOAUTH2).

This is the recommended Gmail connection for large mailboxes. It reuses the
Desktop ``credentials.json`` from the Cloud project, stores its token in
``token-imap.json`` (never ``token.json``), and speaks IMAP to
``imap.gmail.com`` the way Outlook and Thunderbird do.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable, Optional

from ..oauth import (
    IMAP_OAUTH_SCOPES,
    access_token_needs_refresh,
    load_or_authorize,
    refresh_credentials,
    resolve_gmail_address,
    xoauth2_bytes,
)
from ..paths import default_imap_token_path
from .base import BackendError, MissingOAuthDependencies, OAUTH_INSTALL_HINT, oauth_packages_available
from .imap import IMAP_HOST, IMAP_PORT, ImapBackend


class GmailImapOAuthBackend(ImapBackend):
    """IMAP to Gmail using a Google access token instead of an App Password."""

    name = "Gmail (Google sign-in)"

    def __init__(
        self,
        credentials_path: Optional[str] = None,
        token_path: Optional[str] = None,
        imap_factory: Optional[Callable[[], object]] = None,
        token_provider: Optional[Callable[[], tuple[str, str]]] = None,
        creds: Any = None,
        email_address: Optional[str] = None,
        email_resolver: Optional[Callable[[Any], str]] = None,
    ) -> None:
        super().__init__(
            username=email_address or "",
            password="oauth",  # unused; login is XOAUTH2
            host=IMAP_HOST,
            port=IMAP_PORT,
            security="ssl",
            imap_factory=imap_factory,
        )
        self.credentials_path = str(Path(credentials_path).expanduser()) if credentials_path else ""
        self.token_path = str(
            Path(token_path).expanduser()
            if token_path
            else default_imap_token_path(self.credentials_path or None)
        )
        self._token_provider = token_provider
        self._creds = creds
        self._email = (email_address or "").strip()
        self._access_token = ""
        self._email_resolver = email_resolver
        if self._email:
            self.username = self._email
            self.email_address = self._email

    def connect(self) -> None:
        with self._hold_connection():
            self._connect_locked()

    def _connect_locked(self) -> None:
        self._closing = False
        if self._token_provider is None and not self.credentials_path and self._creds is None:
            raise BackendError(
                "Choose a Desktop OAuth credentials.json file. "
                "See docs/GMAIL_OAUTH_SETUP.md for click-by-click setup."
            )
        if self._token_provider is None and self._creds is None and not oauth_packages_available():
            raise MissingOAuthDependencies(OAUTH_INSTALL_HINT)
        try:
            self._ensure_oauth()
            client = self._open_client()
            self._login_client(client)
            self._imap = client
            self._session_wanted = True
            self._load_capabilities()
            self._discover_folders()
        except (BackendError, MissingOAuthDependencies):
            self.disconnect(closing=False)
            raise
        except Exception as exc:
            self.disconnect(closing=False)
            raise BackendError(
                "Could not sign in to Gmail over IMAP with Google. "
                f"{_safe_cause(exc)} "
                "Personal Gmail accounts have IMAP always on. "
                "If this is a Google Workspace account, ask the admin whether IMAP is allowed."
            ) from exc

    def account_key(self) -> str:
        # IMAP UIDs, not Gmail REST message ids. Old gmail-api: cache rows stay unused.
        label = (self._email or self.username or "gmail").lower()
        return f"imap:{IMAP_HOST}:{label}"

    def account_label(self) -> str:
        return self._email or self.username or "Gmail"

    def _ensure_oauth(self) -> None:
        if self._token_provider is not None:
            email, token = self._token_provider()
            self._email = email
            self.username = email
            self.email_address = email
            self._access_token = token
            return
        if self._creds is None:
            self._creds = load_or_authorize(
                self.credentials_path,
                self.token_path,
                IMAP_OAUTH_SCOPES,
            )
        elif access_token_needs_refresh(self._creds):
            self._creds = refresh_credentials(self._creds, self.token_path)
        token = getattr(self._creds, "token", None) or ""
        if not self._email:
            if self._email_resolver:
                self._email = self._email_resolver(self._creds)
            else:
                self._email = resolve_gmail_address(self._creds)
        self.username = self._email
        self.email_address = self._email
        self._access_token = token

    def _ensure_session(self) -> None:
        if self._closing:
            raise BackendError("The mailbox connection is closing.")
        if (
            self._creds is not None
            and self._session_wanted
            and access_token_needs_refresh(self._creds)
        ):
            # Close the old socket and refresh before Gmail drops the hour-long
            # OAuth IMAP session. refresh_credentials must not no-op while the
            # access token is still marked valid but inside the skew window.
            self._reconnect()
            return
        if self._token_provider is not None and self._imap is None and self._session_wanted:
            email, token = self._token_provider()
            self._email = email
            self.username = email
            self._access_token = token
        super()._ensure_session()

    def _login_client(self, client) -> None:
        self._ensure_oauth()
        raw = xoauth2_bytes(self.username, getattr(self, "_access_token", "") or "")

        def _auth(_challenge):
            # Empty response finishes the error-challenge path described by Google.
            if _challenge:
                return b""
            return raw

        authenticate = getattr(client, "authenticate", None)
        if not callable(authenticate):
            raise BackendError("This IMAP client does not support AUTHENTICATE XOAUTH2.")
        typ, _ = authenticate("XOAUTH2", _auth)
        if typ != "OK":
            raise BackendError("Gmail IMAP XOAUTH2 sign-in failed. Connect again to refresh Google access.")

    def _reconnect(self) -> None:
        if self._creds is not None:
            try:
                self._creds = refresh_credentials(self._creds, self.token_path)
            except Exception:
                if access_token_needs_refresh(self._creds):
                    raise
        super()._reconnect()


_TOKEN_RE = re.compile(r"(ya29\.[A-Za-z0-9._\-]+|Bearer\s+\S+)", re.IGNORECASE)


def _safe_cause(exc: BaseException) -> str:
    text = str(exc).strip() or exc.__class__.__name__
    text = _TOKEN_RE.sub("[token]", text)
    text = re.sub(r"\s+", " ", text)
    if len(text) > 180:
        text = text[:177] + "..."
    return text
