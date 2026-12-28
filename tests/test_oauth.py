"""OAuth helpers for Gmail IMAP XOAUTH2. No live Google handshake."""

from __future__ import annotations

import base64
import json
from types import SimpleNamespace

from email_cleanup_tool.oauth import (
    IMAP_OAUTH_SCOPES,
    SCOPE_FULL,
    SCOPE_MODIFY,
    email_from_id_token,
    legacy_modify_token_present,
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
