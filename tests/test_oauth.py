"""OAuth helpers for Gmail IMAP XOAUTH2. No live Google handshake."""

from __future__ import annotations

import base64
import json
from types import SimpleNamespace

from datetime import datetime, timedelta, timezone

import pytest

from email_cleanup_tool.oauth import (
    IMAP_OAUTH_SCOPES,
    SCOPE_FULL,
    SCOPE_MODIFY,
    access_token_needs_refresh,
    email_from_id_token,
    legacy_modify_token_present,
    load_or_authorize,
    refresh_credentials,
    resolve_gmail_address,
    scopes_satisfied,
    token_has_full_mail_scope,
    xoauth2_bytes,
)
from email_cleanup_tool.paths import default_imap_token_path, default_token_path


def _id_token(email: str) -> str:
    payload = base64.urlsafe_b64encode(json.dumps({"email": email}).encode("utf-8")).decode("ascii").rstrip("=")
    return f"header.{payload}.sig"


def test_xoauth2_payload_matches_google_format():
    raw = xoauth2_bytes("user@gmail.com", "ya29.token")
    assert raw == b"user=user@gmail.com\x01auth=Bearer ya29.token\x01\x01"


def test_imap_token_path_is_separate_from_legacy_api_token(tmp_path):
    creds = tmp_path / "credentials.json"
    creds.write_text("{}", encoding="utf-8")
    assert default_token_path(str(creds)).name == "token.json"
    assert default_imap_token_path(str(creds)).name == "token-imap.json"
    assert default_token_path(str(creds)) != default_imap_token_path(str(creds))


def test_modify_only_token_is_not_enough_for_imap():
    creds = SimpleNamespace(scopes=[SCOPE_MODIFY])
    assert token_has_full_mail_scope(creds) is False
    assert scopes_satisfied(creds, IMAP_OAUTH_SCOPES) is False
    full = SimpleNamespace(scopes=[SCOPE_FULL, "openid"])
    assert token_has_full_mail_scope(full) is True


def test_legacy_token_json_is_detected(tmp_path):
    creds = tmp_path / "credentials.json"
    creds.write_text("{}", encoding="utf-8")
    token = tmp_path / "token.json"
    token.write_text(json.dumps({"scopes": [SCOPE_MODIFY], "token": "x"}), encoding="utf-8")
    assert legacy_modify_token_present(str(creds)) is True


def test_email_comes_from_id_token_not_gmail_api():
    creds = SimpleNamespace(id_token=_id_token("owner@gmail.com"), token="access")
    assert email_from_id_token(creds.id_token) == "owner@gmail.com"
    assert resolve_gmail_address(creds) == "owner@gmail.com"


class _FakeCreds:
    def __init__(self, *, valid=True, expired=False, expiry=None, refresh_error=None):
        self.valid = valid
        self.expired = expired
        self.expiry = expiry
        self.refresh_token = "refresh"
        self.token = "access"
        self.scopes = [SCOPE_FULL]
        self.refresh_error = refresh_error
        self.refresh_calls = 0

    def refresh(self, _request):
        self.refresh_calls += 1
        if self.refresh_error:
            raise self.refresh_error
        self.valid = True
        self.expired = False
        self.token = "access-refreshed"
        self.expiry = datetime.now(timezone.utc) + timedelta(hours=1)

    def to_json(self):
        return json.dumps({"token": self.token, "scopes": self.scopes})


def test_refresh_credentials_renews_token_inside_skew_window(tmp_path):
    creds = _FakeCreds(expiry=datetime.now(timezone.utc) + timedelta(seconds=30))
    assert creds.valid is True
    assert access_token_needs_refresh(creds) is True
    refreshed = refresh_credentials(creds, str(tmp_path / "token-imap.json"), request=object())
    assert refreshed.refresh_calls == 1
    assert refreshed.token == "access-refreshed"


def test_load_or_authorize_falls_back_when_refresh_token_is_revoked(tmp_path):
    creds_path = tmp_path / "credentials.json"
    creds_path.write_text("{}", encoding="utf-8")
    token_path = tmp_path / "token-imap.json"
    token_path.write_text(
        json.dumps({"scopes": [SCOPE_FULL], "refresh_token": "refresh"}),
        encoding="utf-8",
    )
    saved = _FakeCreds(valid=False, expired=True, refresh_error=RuntimeError("invalid_grant"))
    fresh = _FakeCreds()

    class FakeCredentials:
        @staticmethod
        def from_authorized_user_file(_path, _scopes=None):
            return saved

    class FakeFlow:
        @staticmethod
        def from_client_secrets_file(_path, _scopes):
            return FakeFlow()

        def run_local_server(self, port=0, prompt="consent"):
            return fresh

    result = load_or_authorize(
        str(creds_path),
        str(token_path),
        IMAP_OAUTH_SCOPES,
        credentials_cls=FakeCredentials,
        request_cls=lambda: object(),
        flow_cls=FakeFlow,
    )
    assert result is fresh
    assert saved.refresh_calls == 1
    assert token_path.read_text(encoding="utf-8")


def test_recorded_token_scopes_are_not_replaced_by_requested_scopes(tmp_path):
    credentials = pytest.importorskip("google.oauth2.credentials")
    token_path = tmp_path / "token-imap.json"
    token_path.write_text(
        json.dumps(
            {
                "token": "access",
                "refresh_token": "refresh",
                "token_uri": "https://oauth2.googleapis.com/token",
                "client_id": "id",
                "client_secret": "secret",
                "scopes": [SCOPE_MODIFY],
            }
        ),
        encoding="utf-8",
    )
    loaded = credentials.Credentials.from_authorized_user_file(str(token_path), [SCOPE_FULL])
    assert SCOPE_FULL in set(loaded.scopes or [])
    from email_cleanup_tool.oauth import recorded_token_scopes

    assert recorded_token_scopes(token_path) == {SCOPE_MODIFY}

    creds_path = tmp_path / "credentials.json"
    creds_path.write_text("{}", encoding="utf-8")
    fresh = _FakeCreds()

    class FakeFlow:
        @staticmethod
        def from_client_secrets_file(_path, _scopes):
            return FakeFlow()

        def run_local_server(self, port=0, prompt="consent"):
            return fresh

    result = load_or_authorize(
        str(creds_path),
        str(token_path),
        IMAP_OAUTH_SCOPES,
        credentials_cls=credentials.Credentials,
        request_cls=lambda: object(),
        flow_cls=FakeFlow,
    )
    assert result is fresh
