"""Optional Gmail API OAuth 2.0 backend."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

from ..headers import decode_mime_header, parse_date_header, parse_from_header
from ..models import (
    DeleteMode,
    DeleteResult,
    FolderId,
    IdPage,
    PageCursor,
    PageResult,
    SpamMessage,
)
from ..paths import default_token_path
from ..queries import (
    GMAIL_DELETE_BATCH,
    chunk_ids,
    gmail_list_kwargs,
    gmail_permanent_delete_body,
    gmail_trash_modify_body,
)
from .base import (
    OAUTH_INSTALL_HINT,
    BackendError,
    CancelCallback,
    MissingOAuthDependencies,
    ProgressCallback,
    SpamBackend,
    oauth_packages_available,
)

SCOPE_MODIFY = "https://www.googleapis.com/auth/gmail.modify"
SCOPE_FULL = "https://mail.google.com/"
METADATA_HEADERS = ["From", "Subject", "Date"]
BATCH_GET_SIZE = 40
DELETE_BATCH = GMAIL_DELETE_BATCH
MAX_RETRIES = 5


def scopes_for_mode(mode: Optional[DeleteMode] = None, permanent: bool = False) -> list[str]:
    if permanent or mode is DeleteMode.PERMANENT:
        return [SCOPE_FULL]
    return [SCOPE_MODIFY]


def _header_map(payload: dict) -> dict[str, str]:
    headers = {}
    for item in (payload or {}).get("headers") or []:
        name = (item.get("name") or "").lower()
        headers[name] = item.get("value") or ""
    return headers


def extract_plain_text_from_gmail(payload: dict) -> str:
    """Walk a Gmail API payload and return the best plain-text body."""
    if not payload:
        return ""

    def decode_body(body: dict) -> str:
        data = (body or {}).get("data")
        if not data:
            return ""
        import base64

        padded = data + "=" * (-len(data) % 4)
        try:
            raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        except Exception:
            return ""
        return raw.decode("utf-8", errors="replace")

    mime = (payload.get("mimeType") or "").lower()
    if mime == "text/plain":
        return decode_body(payload.get("body") or {}).strip()
    parts = payload.get("parts") or []
    plain: list[str] = []
    html: list[str] = []
    for part in parts:
        text = extract_plain_text_from_gmail(part)
        part_mime = (part.get("mimeType") or "").lower()
        if part_mime == "text/html" or (text and part_mime.startswith("multipart")):
            if part_mime == "text/html":
                html.append(text)
            elif text:
                plain.append(text)
        elif text:
            if part_mime == "text/plain" or not part_mime:
                plain.append(text)
            else:
                html.append(text)
    if mime == "text/html":
        html.append(decode_body(payload.get("body") or {}))
    if plain:
        return "\n".join(plain).strip()
    if html:
        import re

        joined = "\n".join(html)
        stripped = re.sub(r"(?s)<[^>]+>", " ", joined)
        return re.sub(r"\s+", " ", stripped).strip()
    snippet_body = decode_body(payload.get("body") or {})
    return snippet_body.strip()


class GmailApiBackend(SpamBackend):
    """Official Gmail API backend using a Desktop OAuth client.

    ``messages.get(..., format="metadata")`` supplies From/Subject/Date and
    ``sizeEstimate``. Full bodies are requested only for the reading pane.
    Trash uses ``batchModify``; permanent delete uses ``batchDelete`` and the
    ``https://mail.google.com/`` scope.
    """

    name = "Gmail API (OAuth 2.0)"

    def __init__(
        self,
        credentials_path: Optional[str] = None,
        token_path: Optional[str] = None,
        service: Any = None,
        scopes: Optional[Sequence[str]] = None,
        request_permanent_scope: bool = False,
    ) -> None:
        self.credentials_path = str(Path(credentials_path).expanduser()) if credentials_path else ""
        self.token_path = str(
            Path(token_path).expanduser()
            if token_path
            else default_token_path(self.credentials_path or None)
        )
        self._service = service
        self._scopes = list(scopes) if scopes else scopes_for_mode(permanent=request_permanent_scope)
        self._email = ""
        self._connected = service is not None

    def connect(self) -> None:
        if self._service is not None:
            self._connected = True
            self._load_profile()
            return
        if not oauth_packages_available():
            raise MissingOAuthDependencies(OAUTH_INSTALL_HINT)
        if not self.credentials_path or not Path(self.credentials_path).is_file():
            raise BackendError(
                "Choose a Desktop OAuth credentials.json file. "
                "See docs/GMAIL_OAUTH_SETUP.md for click-by-click setup."
            )
        creds = self._load_or_authorize()
        from googleapiclient.discovery import build

        self._service = build("gmail", "v1", credentials=creds, cache_discovery=False)
        self._connected = True
        self._load_profile()

    def disconnect(self) -> None:
        self._connected = False
        # Keep the service object so a reconnect can reuse the authorized session
        # when tests inject a mock. Live sessions simply drop the connected flag.

    def is_connected(self) -> bool:
        return self._connected and self._service is not None

    def account_key(self) -> str:
        label = self._email or Path(self.credentials_path or "gmail-api").name
        return f"gmail-api:{label.lower()}"

    def account_label(self) -> str:
        return self._email or "Gmail API account"

    def ensure_permanent_scope(self) -> None:
        """Permanent delete requires https://mail.google.com/; re-consent if needed."""
        if SCOPE_FULL in self._scopes:
            return
        if self._service is not None and not self.credentials_path:
            # Injected mock service: tests decide capability.
            self._scopes = [SCOPE_FULL]
            return
        self._scopes = [SCOPE_FULL]
        self._service = None
        self._connected = False
        self.connect()

    def _load_profile(self) -> None:
        try:
            profile = self._execute(self._service.users().getProfile(userId="me"))
            self._email = (profile or {}).get("emailAddress") or ""
        except Exception:
            self._email = self._email or ""

    def _load_or_authorize(self):
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow

        creds = None
        token_file = Path(self.token_path)
        if token_file.is_file():
            creds = Credentials.from_authorized_user_file(str(token_file), self._scopes)
        if creds and creds.valid and self._scopes_satisfied(creds):
            return creds
        if creds and creds.expired and creds.refresh_token and self._scopes_satisfied(creds):
            creds.refresh(Request())
            token_file.write_text(creds.to_json(), encoding="utf-8")
            return creds
        flow = InstalledAppFlow.from_client_secrets_file(self.credentials_path, self._scopes)
        creds = flow.run_local_server(port=0, prompt="consent")
        token_file.parent.mkdir(parents=True, exist_ok=True)
        token_file.write_text(creds.to_json(), encoding="utf-8")
        return creds

    def _scopes_satisfied(self, creds: Any) -> bool:
        granted = set(getattr(creds, "scopes", None) or [])
        if not granted:
            return True
        if SCOPE_FULL in granted:
            return True
        return set(self._scopes).issubset(granted)

    def _require(self) -> Any:
        if not self.is_connected():
            raise BackendError("Not connected to the Gmail API.")
        return self._service

    def _execute(self, request: Any) -> Any:
        delay = 0.5
        last_error: Optional[Exception] = None
        for attempt in range(MAX_RETRIES):
            try:
                return request.execute()
            except Exception as exc:
                last_error = exc
                status = getattr(getattr(exc, "resp", None), "status", None)
                text = str(exc).lower()
                retryable = status in {429, 500, 503} or "rate" in text or "backend" in text
                if not retryable or attempt == MAX_RETRIES - 1:
                    break
                time.sleep(delay)
                delay = min(delay * 2, 8)
        raise BackendError(f"Gmail API request failed: {last_error}") from last_error

    def fetch_page(
        self,
        folder: FolderId,
        page_size: int,
        cursor: Optional[PageCursor] = None,
        progress: Optional[ProgressCallback] = None,
        cancelled: Optional[CancelCallback] = None,
        newer_than_uid: Optional[str] = None,
    ) -> PageResult:
        service = self._require()
        # Honor the caller's header count. Gmail ``messages.list`` itself caps
        # ``maxResults`` at 500, so counts above 500 are filled by extra list pages.
        page_size = max(1, int(page_size))
        remaining = page_size
        token = None if newer_than_uid else (cursor.token if cursor else None)
        collected_ids: list[str] = []
        estimate: Optional[int] = None
        next_token: Optional[str] = token
        known_newest = newer_than_uid

        while remaining > 0:
            if cancelled and cancelled():
                break
            request = service.users().messages().list(
                **gmail_list_kwargs(
                    folder,
                    page_token=next_token,
                    page_size=min(remaining, 500),
                )
            )
            response = self._execute(request) or {}
            estimate = response.get("resultSizeEstimate", estimate)
            batch_ids = [item["id"] for item in response.get("messages") or [] if item.get("id")]
            if known_newest:
                fresh: list[str] = []
                hit_known = False
                for msg_id in batch_ids:
                    if msg_id == known_newest:
                        hit_known = True
                        break
                    fresh.append(msg_id)
                batch_ids = fresh
                if hit_known:
                    collected_ids.extend(batch_ids)
                    next_token = None
                    break
            collected_ids.extend(batch_ids)
            next_token = response.get("nextPageToken")
            remaining = page_size - len(collected_ids)
            if not next_token or not batch_ids:
                break

        messages: list[SpamMessage] = []
        loaded = 0
        for start in range(0, len(collected_ids), BATCH_GET_SIZE):
            if cancelled and cancelled():
                break
            chunk = collected_ids[start : start + BATCH_GET_SIZE]
            messages.extend(self._fetch_metadata_chunk(chunk))
            loaded = len(messages)
            if progress:
                progress(
                    f"Loaded {loaded} / {len(collected_ids)}...",
                    loaded,
                    estimate or len(collected_ids),
                )

        complete = (not next_token) and not (cancelled and cancelled())
        if newer_than_uid:
            complete = True if not (cancelled and cancelled()) else False
        newest = collected_ids[0] if collected_ids else (cursor.newest_uid if cursor else None)
        oldest = collected_ids[-1] if collected_ids else (cursor.oldest_uid if cursor else None)
        return PageResult(
            messages=messages,
            cursor=PageCursor(
                token=None if newer_than_uid else next_token,
                oldest_uid=oldest,
                newest_uid=newest or (cursor.newest_uid if cursor else None),
                complete=complete,
            ),
            estimated_total=estimate,
            fetched_count=len(messages),
        )

    def _fetch_metadata_chunk(self, msg_ids: Sequence[str]) -> list[SpamMessage]:
        service = self._require()
        results: dict[str, dict] = {}

        def _callback_factory(msg_id: str) -> Callable:
            def _callback(request_id: str, response: Any, exception: Any) -> None:
                if exception is None and response:
                    results[msg_id] = response
            return _callback

        used_batch = False
        try:
            new_batch = getattr(service, "new_batch_http_request", None)
            if callable(new_batch):
                batch = new_batch()
                for msg_id in msg_ids:
                    batch.add(
                        service.users().messages().get(
                            userId="me",
                            id=msg_id,
                            format="metadata",
                            metadataHeaders=METADATA_HEADERS,
                        ),
                        callback=_callback_factory(msg_id),
                    )
                batch.execute()
                used_batch = True
        except Exception:
            used_batch = False
            results.clear()

        messages: list[SpamMessage] = []
        for msg_id in msg_ids:
            payload = results.get(msg_id)
            if payload is None:
                payload = self._execute(
                    service.users().messages().get(
                        userId="me",
                        id=msg_id,
                        format="metadata",
                        metadataHeaders=METADATA_HEADERS,
                    )
                )
            messages.append(self._message_from_metadata(payload or {"id": msg_id}))
        _ = used_batch
        return messages

    def _message_from_metadata(self, payload: dict) -> SpamMessage:
        headers = _header_map(payload.get("payload") or {})
        display, sender = parse_from_header(headers.get("from", ""))
        date_val, date_raw = parse_date_header(headers.get("date", ""))
        size_bytes = int(payload.get("sizeEstimate") or 0)
        return SpamMessage(
            msg_id=str(payload.get("id") or ""),
            sender_email=sender,
            display_name=display,
            subject=decode_mime_header(headers.get("subject", "")),
            date=date_val,
            date_raw=date_raw,
            from_raw=headers.get("from", ""),
            snippet=payload.get("snippet") or "",
            size_bytes=size_bytes,
        )

    def get_message_body(self, folder: FolderId, msg_id: str) -> str:
        service = self._require()
        payload = self._execute(
            service.users().messages().get(userId="me", id=msg_id, format="full")
        ) or {}
        text = extract_plain_text_from_gmail(payload.get("payload") or {})
        if text:
            return text
        return payload.get("snippet") or ""

    def search_sender_ids(
        self,
        folder: FolderId,
        sender_email: str,
        page_size: int = 500,
        cursor: Optional[PageCursor] = None,
        cancelled: Optional[CancelCallback] = None,
    ) -> IdPage:
        service = self._require()
        page_size = max(1, min(int(page_size), 500))
        if cancelled and cancelled():
            return IdPage(ids=[], cursor=PageCursor(complete=False), estimated_total=0)
        response = self._execute(
            service.users().messages().list(
                **gmail_list_kwargs(
                    folder,
                    sender_email=sender_email,
                    page_token=cursor.token if cursor else None,
                    page_size=page_size,
                )
            )
        ) or {}
        ids = [item["id"] for item in response.get("messages") or [] if item.get("id")]
        next_token = response.get("nextPageToken")
        return IdPage(
            ids=ids,
            cursor=PageCursor(token=next_token, complete=not next_token),
            estimated_total=response.get("resultSizeEstimate"),
        )

    def delete_ids(
        self,
        folder: FolderId,
        msg_ids: Sequence[str],
        mode: DeleteMode,
        progress: Optional[ProgressCallback] = None,
        cancelled: Optional[CancelCallback] = None,
    ) -> DeleteResult:
        service = self._require()
        ids = [str(msg_id) for msg_id in dict.fromkeys(msg_ids)]
        result = DeleteResult(requested=len(ids))
        if mode is DeleteMode.PERMANENT:
            try:
                self.ensure_permanent_scope()
                service = self._require()
            except Exception as exc:
                result.errors.append(str(exc))
                return result
        processed = 0
        for batch in chunk_ids(ids, DELETE_BATCH):
            if cancelled and cancelled():
                result.errors.append("Deletion cancelled.")
                break
            try:
                if mode is DeleteMode.TRASH:
                    self._execute(
                        service.users().messages().batchModify(
                            userId="me",
                            body=gmail_trash_modify_body(batch, folder),
                        )
                    )
                else:
                    self._execute(
                        service.users().messages().batchDelete(
                            userId="me",
                            body=gmail_permanent_delete_body(batch),
                        )
                    )
                result.deleted += len(batch)
                result.deleted_ids.extend(batch)
            except Exception as exc:
                result.errors.append(f"Batch starting at {batch[0]} failed: {exc}")
            processed += len(batch)
            if progress:
                progress(f"Deleted {min(processed, len(ids))} / {len(ids)}...", processed, len(ids))
        _ = folder
        return result
