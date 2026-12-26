"""Offline fakes for IMAP and the Gmail API. No network or OAuth required."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class FakeImapMessage:
    uid: int
    from_header: str
    subject: str
    date: str
    size: int
    body: str
    gm_msgid: int
    folder: str = "SPAM"


class FakeIMAP:
    """Minimal IMAP4_SSL stand-in that records commands for assertions."""

    def __init__(
        self,
        messages: Optional[list[FakeImapMessage]] = None,
        list_lines: Optional[list[bytes]] = None,
        supports_move: bool = True,
    ) -> None:
        self.messages = list(messages or [])
        self.commands: list[tuple] = []
        self.selected = "[Gmail]/Spam"
        self.logged_in = False
        self.fail_login = False
        self.supports_move = supports_move
        self.starttls_called = False
        self.list_lines = list_lines or [
            b'(\\HasNoChildren \\Inbox) "/" "INBOX"',
            b'(\\HasNoChildren \\Spam) "/" "[Gmail]/Spam"',
            b'(\\HasNoChildren \\Trash) "/" "[Gmail]/Trash"',
        ]

    def login(self, user, password):
        self.commands.append(("LOGIN", user, "***"))
        if self.fail_login:
            raise Exception("AUTHENTICATIONFAILED")
        self.logged_in = True
        return "OK", [b"Logged in"]

    def logout(self):
        self.commands.append(("LOGOUT",))
        self.logged_in = False
        return "BYE", [b"bye"]

    def shutdown(self):
        self.logged_in = False

    def starttls(self):
        self.starttls_called = True
        self.commands.append(("STARTTLS",))
        return "OK", [b"Begin TLS"]

    def capability(self):
        self.commands.append(("CAPABILITY",))
        caps = "IMAP4REV1 UIDPLUS"
        if self.supports_move:
            caps += " MOVE"
        return "OK", [caps.encode("ascii")]

    def list(self, *args, **kwargs):
        self.commands.append(("LIST", args))
        return "OK", list(self.list_lines)

    def xlist(self, *args, **kwargs):
        return self.list(*args, **kwargs)

    def select(self, mailbox):
        name = mailbox.strip('"')
        self.selected = name
        self.commands.append(("SELECT", name))
        count = len(self._in_selected())
        return "OK", [str(count).encode("ascii")]

    def uid(self, command, *args):
        command = command.upper()
        self.commands.append(("UID", command, args))
        if command == "SEARCH":
            return self._search(args)
        if command == "FETCH":
            return self._fetch(args)
        if command == "STORE":
            return self._store(args)
        if command == "COPY":
            return self._copy(args)
        if command == "MOVE":
            return self._move(args)
        if command == "EXPUNGE":
            return "OK", [b""]
        return "NO", [b"unknown"]

    def expunge(self):
        self.commands.append(("EXPUNGE",))
        self.messages = [m for m in self.messages if not getattr(m, "deleted", False)]
        return "OK", [b""]

    def _folder_key(self) -> str:
        name = self.selected.lower()
        if any(token in name for token in ("spam", "junk", "bulk")):
            return "SPAM"
        if any(token in name for token in ("trash", "bin", "deleted")):
            return "TRASH"
        return "INBOX"

    def _in_selected(self) -> list[FakeImapMessage]:
        key = self._folder_key()
        return [m for m in self.messages if m.folder == key and not getattr(m, "deleted", False)]

    def _search(self, args):
        criteria = " ".join(str(a) for a in args if a is not None)
        found = self._in_selected()
        upper = criteria.upper()
        if upper.startswith("FROM "):
            needle = criteria.split("FROM", 1)[1].strip().strip('"').lower()
            found = [m for m in found if needle in m.from_header.lower()]
        elif upper.startswith("UID "):
            spec = criteria.split("UID", 1)[1].strip()
            if ":" in spec:
                start_s, end_s = spec.split(":", 1)
                start = int(start_s)
                end = None if end_s == "*" else int(end_s)
                found = [m for m in found if m.uid >= start and (end is None or m.uid <= end)]
        elif upper.startswith("X-GM-MSGID"):
            gm = int(criteria.split()[-1])
            found = [m for m in found if m.gm_msgid == gm]
        uids = " ".join(str(m.uid) for m in sorted(found, key=lambda m: m.uid))
        return "OK", [uids.encode("ascii")]

    def _parse_uid_set(self, uid_set: str) -> list[int]:
        result = []
        for part in str(uid_set).split(","):
            part = part.strip()
            if part.isdigit():
                result.append(int(part))
        return result

    def _fetch(self, args):
        uid_set = args[0]
        spec = str(args[1]) if len(args) > 1 else ""
        wanted = set(self._parse_uid_set(uid_set))
        data = []
        for message in self._in_selected():
            if message.uid not in wanted:
                continue
            if "BODY.PEEK[]" in spec or "BODY[]" in spec:
                raw = (
                    f"From: {message.from_header}\r\n"
                    f"Subject: {message.subject}\r\n"
                    f"Date: {message.date}\r\n"
                    f"\r\n"
                    f"{message.body}"
                ).encode("utf-8")
                meta = f"{message.uid} (UID {message.uid} BODY[] {{{len(raw)}}}".encode("ascii")
                data.append((meta, raw))
            else:
                headers = (
                    f"From: {message.from_header}\r\n"
                    f"Subject: {message.subject}\r\n"
                    f"Date: {message.date}\r\n"
                    f"\r\n"
                ).encode("utf-8")
                meta = (
                    f"{message.uid} (UID {message.uid} RFC822.SIZE {message.size} "
                    f"X-GM-MSGID {message.gm_msgid} BODY[HEADER.FIELDS (FROM SUBJECT DATE)] "
                    f"{{{len(headers)}}}"
                ).encode("ascii")
                data.append((meta, headers))
        data.append(b")")
        return "OK", data

    def _store(self, args):
        uid_set = args[0]
        for uid in self._parse_uid_set(uid_set):
            for message in self.messages:
                if message.uid == uid and message.folder == self._folder_key():
                    message.deleted = True
        return "OK", [b"STORE"]

    def _copy(self, args):
        uid_set, dest = args[0], str(args[1]).strip('"')
        dest_l = dest.lower()
        dest_key = "TRASH" if any(token in dest_l for token in ("trash", "bin", "deleted")) else dest
        next_uid = max((m.uid for m in self.messages), default=0) + 1
        for uid in self._parse_uid_set(uid_set):
            for message in list(self.messages):
                if message.uid == uid and message.folder == self._folder_key():
                    clone = FakeImapMessage(
                        uid=next_uid,
                        from_header=message.from_header,
                        subject=message.subject,
                        date=message.date,
                        size=message.size,
                        body=message.body,
                        gm_msgid=message.gm_msgid,
                        folder=dest_key,
                    )
                    next_uid += 1
                    self.messages.append(clone)
        return "OK", [b"COPY"]

    def _move(self, args):
        if not self.supports_move:
            return "NO", [b"MOVE not supported"]
        self._copy(args)
        self._store((args[0], "+FLAGS", r"(\Deleted)"))
        self.expunge()
        return "OK", [b"MOVE"]


class _Call:
    def __init__(self, fn, **kwargs):
        self.fn = fn
        self.kwargs = kwargs

    def execute(self):
        return self.fn(**self.kwargs)


class FakeGmailService:
    """Records list/get/batchModify/batchDelete calls for offline assertions."""

    def __init__(self, messages: list[dict], page_size_cap: int = 500) -> None:
        # Keep the Gmail resource method name ``messages()``; store payloads separately.
        self._store = {m["id"]: dict(m) for m in messages}
        self.order = [m["id"] for m in messages]
        self.page_size_cap = page_size_cap
        self.list_calls: list[dict] = []
        self.get_calls: list[dict] = []
        self.modify_calls: list[dict] = []
        self.delete_calls: list[dict] = []
        self.profile = {"emailAddress": "user@gmail.com"}

    def users(self):
        return self

    def getProfile(self, userId="me"):
        return _Call(lambda **kwargs: self.profile)

    def messages(self):
        return self

    def list(self, **kwargs):
        self.list_calls.append(dict(kwargs))
        return _Call(self._list, **kwargs)

    def get(self, **kwargs):
        self.get_calls.append(dict(kwargs))
        return _Call(self._get, **kwargs)

    def batchModify(self, **kwargs):
        self.modify_calls.append(dict(kwargs))
        return _Call(self._batch_modify, **kwargs)

    def batchDelete(self, **kwargs):
        self.delete_calls.append(dict(kwargs))
        return _Call(self._batch_delete, **kwargs)

    def new_batch_http_request(self, callback=None):
        return FakeBatch()

    def _visible(self, label: str) -> list[str]:
        ids = []
        for msg_id in self.order:
            payload = self._store.get(msg_id)
            if not payload:
                continue
            labels = set(payload.get("labelIds") or [])
            if "TRASH" in labels:
                continue
            if label in labels:
                ids.append(msg_id)
        return ids

    def _list(self, **kwargs):
        labels = kwargs.get("labelIds") or ["SPAM"]
        label = labels[0]
        ids = self._visible(label)
        query = kwargs.get("q") or ""
        if query.startswith("from:"):
            needle = query[5:].lower()
            filtered = []
            for msg_id in ids:
                from_header = self._header(self._store[msg_id], "From").lower()
                if needle in from_header:
                    filtered.append(msg_id)
            ids = filtered
        token = kwargs.get("pageToken")
        start = int(token) if token and str(token).isdigit() else 0
        size = min(int(kwargs.get("maxResults") or 100), self.page_size_cap)
        page = ids[start : start + size]
        next_token = str(start + size) if start + size < len(ids) else None
        return {
            "messages": [{"id": msg_id} for msg_id in page],
            "nextPageToken": next_token,
            "resultSizeEstimate": len(ids),
        }

    def _header(self, payload: dict, name: str) -> str:
        for item in (payload.get("payload") or {}).get("headers") or []:
            if item.get("name") == name:
                return item.get("value") or ""
        return ""

    def _get(self, **kwargs):
        msg_id = kwargs["id"]
        payload = self._store[msg_id]
        if kwargs.get("format") == "full":
            return payload
        # metadata format still includes sizeEstimate
        return {
            "id": msg_id,
            "sizeEstimate": payload.get("sizeEstimate", 0),
            "snippet": payload.get("snippet", ""),
            "payload": payload.get("payload"),
            "labelIds": payload.get("labelIds"),
        }

    def _batch_modify(self, **kwargs):
        body = kwargs.get("body") or {}
        for msg_id in body.get("ids") or []:
            payload = self._store.get(msg_id)
            if not payload:
                continue
            labels = set(payload.get("labelIds") or [])
            labels.update(body.get("addLabelIds") or [])
            labels.difference_update(body.get("removeLabelIds") or [])
            payload["labelIds"] = list(labels)
        return {}

    def _batch_delete(self, **kwargs):
        body = kwargs.get("body") or {}
        for msg_id in body.get("ids") or []:
            self._store.pop(msg_id, None)
            if msg_id in self.order:
                self.order.remove(msg_id)
        return {}


class FakeBatch:
    def __init__(self) -> None:
        self._items: list[tuple[Any, Any]] = []

    def add(self, request, callback=None):
        self._items.append((request, callback))

    def execute(self):
        for request, callback in self._items:
            try:
                response = request.execute()
                if callback:
                    callback("id", response, None)
            except Exception as exc:
                if callback:
                    callback("id", None, exc)


def gmail_message(msg_id, from_header, subject, date, size, label="SPAM", body="Hello"):
    import base64

    encoded = base64.urlsafe_b64encode(body.encode("utf-8")).decode("ascii")
    return {
        "id": msg_id,
        "sizeEstimate": size,
        "snippet": body[:40],
        "labelIds": [label],
        "payload": {
            "mimeType": "text/plain",
            "headers": [
                {"name": "From", "value": from_header},
                {"name": "Subject", "value": subject},
                {"name": "Date", "value": date},
            ],
            "body": {"data": encoded},
        },
    }
