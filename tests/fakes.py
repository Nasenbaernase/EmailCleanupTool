"""Offline fakes for IMAP. No network or OAuth required."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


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
        supports_uidplus: bool = True,
    ) -> None:
        self.messages = list(messages or [])
        self.commands: list[tuple] = []
        self.selected = "[Gmail]/Spam"
        self.logged_in = False
        self.fail_login = False
        self.supports_move = supports_move
        self.supports_uidplus = supports_uidplus
        self.supports_xgm = False
        self.move_returns_no = False
        self.search_returns_no = False
        self.literal = None
        self.uidvalidity = 1
        self.uidvalidity_by_folder: dict[str, int] = {}
        self.untagged_responses: dict[str, list[bytes]] = {}
        self.starttls_called = False
        self.fail_authenticate = False
        self.omit_gm_msgid: set[int] = set()
        self.drop_after_commands: Optional[int] = None
        self._command_count = 0
        self.authenticated_as = ""
        self._uid_index: dict[tuple[str, int], FakeImapMessage] = {}
        self._rebuild_index()
        self.list_lines = list_lines or [
            b'(\\HasNoChildren \\Inbox) "/" "INBOX"',
            b'(\\HasNoChildren \\Spam) "/" "[Gmail]/Spam"',
            b'(\\HasNoChildren \\Trash) "/" "[Gmail]/Trash"',
        ]

    def _rebuild_index(self) -> None:
        self._uid_index = {(m.folder, m.uid): m for m in self.messages}

    def _maybe_drop(self) -> None:
        self._command_count += 1
        if self.drop_after_commands is not None and self._command_count > self.drop_after_commands:
            self.drop_after_commands = None
            self.logged_in = False
            raise OSError("socket error: connection reset")

    def login(self, user, password):
        self._maybe_drop()
        self.commands.append(("LOGIN", user, "***"))
        if self.fail_login:
            raise Exception("AUTHENTICATIONFAILED")
        self.logged_in = True
        return "OK", [b"Logged in"]

    def authenticate(self, mechanism, authobject):
        self._maybe_drop()
        payload = authobject(None)
        self.commands.append(("AUTHENTICATE", mechanism, payload))
        if self.fail_authenticate or mechanism != "XOAUTH2":
            authobject(b"error")
            raise Exception("AUTHENTICATE failed")
        text = payload.decode("utf-8", errors="replace") if isinstance(payload, bytes) else str(payload)
        if "auth=Bearer " not in text or not text.startswith("user="):
            raise Exception("AUTHENTICATE failed")
        self.authenticated_as = text.split("\x01", 1)[0][5:]
        self.logged_in = True
        return "OK", [b"Success"]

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
        caps = "IMAP4REV1"
        if self.supports_uidplus:
            caps += " UIDPLUS"
        if self.supports_move:
            caps += " MOVE"
        if getattr(self, "supports_xgm", False):
            caps += " X-GM-EXT-1"
        return "OK", [caps.encode("ascii")]

    def list(self, *args, **kwargs):
        self.commands.append(("LIST", args))
        return "OK", list(self.list_lines)

    def xlist(self, *args, **kwargs):
        return self.list(*args, **kwargs)

    def status(self, mailbox, names):
        self._maybe_drop()
        name = str(mailbox).strip('"')
        self.commands.append(("STATUS", name, names))
        previous = self.selected
        self.selected = name
        uids = [m.uid for m in self._in_selected()]
        validity = self.uidvalidity_by_folder.get(self._folder_key(), self.uidvalidity)
        self.selected = previous
        uidnext = (max(uids) + 1) if uids else 1
        return "OK", [f"{name} (UIDNEXT {uidnext} UIDVALIDITY {validity})".encode("ascii")]

    def select(self, mailbox):
        self._maybe_drop()
        name = mailbox.strip('"')
        self.selected = name
        self.commands.append(("SELECT", name))
        count = len(self._in_selected())
        validity = self.uidvalidity_by_folder.get(self._folder_key(), self.uidvalidity)
        self.untagged_responses["UIDVALIDITY"] = [str(validity).encode("ascii")]
        return "OK", [str(count).encode("ascii")]

    def fetch(self, message_set, spec):
        """Sequence-number FETCH. Sequence 1 is the oldest message in the folder."""
        self._maybe_drop()
        self.commands.append(("FETCH", message_set, spec))
        ordered = sorted(self._in_selected(), key=lambda m: m.uid)
        wanted: set[int] = set()
        for part in str(message_set).split(","):
            part = part.strip()
            if ":" in part:
                start_s, end_s = part.split(":", 1)
                start = 1 if start_s == "*" else int(start_s)
                end = len(ordered) if end_s == "*" else int(end_s)
                for seq in range(start, end + 1):
                    if 1 <= seq <= len(ordered):
                        wanted.add(ordered[seq - 1].uid)
            elif part.isdigit():
                seq = int(part)
                if 1 <= seq <= len(ordered):
                    wanted.add(ordered[seq - 1].uid)
        return self._fetch((",".join(str(uid) for uid in sorted(wanted)), spec))

    def uid(self, command, *args):
        self._maybe_drop()
        command = command.upper()
        self.commands.append(("UID", command, args))
        if command == "SEARCH":
            if self.search_returns_no:
                return "NO", [b"SEARCH failed"]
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
            wanted = set(self._parse_uid_set(str(args[0]) if args else ""))
            self.messages = [
                m
                for m in self.messages
                if not (
                    m.folder == self._folder_key()
                    and m.uid in wanted
                    and getattr(m, "deleted", False)
                )
            ]
            self._rebuild_index()
            return "OK", [b""]
        return "NO", [b"unknown"]

    def expunge(self):
        self.commands.append(("EXPUNGE",))
        self.messages = [m for m in self.messages if not getattr(m, "deleted", False)]
        self._rebuild_index()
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
        criteria = " ".join(
            (a.decode("utf-8") if isinstance(a, bytes) else str(a))
            for a in args
            if a is not None
        )
        found = self._in_selected()
        upper = criteria.upper()
        if "X-GM-RAW" in upper:
            raw = criteria.split("X-GM-RAW", 1)[1].strip().strip('"')
            needle = raw
            if needle.lower().startswith("from:"):
                needle = needle[5:]
            needle = needle.strip().strip('"').lower()
            found = [m for m in found if needle and needle in m.from_header.lower()]
        elif "FROM" in upper:
            if self.literal is not None:
                needle = (
                    self.literal.decode("utf-8")
                    if isinstance(self.literal, bytes)
                    else str(self.literal)
                ).lower()
                self.literal = None
            elif "FROM " in upper:
                needle = criteria.split("FROM", 1)[1].strip().strip('"').lower()
            else:
                needle = ""
            found = [m for m in found if needle and needle in m.from_header.lower()]
        elif upper.startswith("UID "):
            spec = criteria.split("UID", 1)[1].strip()
            if ":" in spec:
                start_s, end_s = spec.split(":", 1)
                start = int(start_s)
                end = None if end_s == "*" else int(end_s)
                folder = self._folder_key()
                if end is not None and end - start <= 50_000:
                    found = []
                    lo, hi = (start, end) if start <= end else (end, start)
                    for uid in range(lo, hi + 1):
                        message = self._uid_index.get((folder, uid))
                        if message is not None and not getattr(message, "deleted", False):
                            found.append(message)
                else:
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
            elif ":" in part:
                start_s, end_s = part.split(":", 1)
                start = int(start_s)
                end = int(end_s)
                lo, hi = (start, end) if start <= end else (end, start)
                result.extend(range(lo, hi + 1))
        return result

    def _fetch(self, args):
        uid_set = args[0]
        spec = str(args[1]) if len(args) > 1 else ""
        wanted = set(self._parse_uid_set(uid_set))
        data = []
        folder = self._folder_key()
        for uid in wanted:
            message = self._uid_index.get((folder, uid))
            if message is None or getattr(message, "deleted", False):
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
                gm = "" if message.uid in self.omit_gm_msgid else f"X-GM-MSGID {message.gm_msgid} "
                meta = (
                    f"{message.uid} (UID {message.uid} RFC822.SIZE {message.size} "
                    f"{gm}BODY[HEADER.FIELDS (FROM SUBJECT DATE)] "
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

    def _record_copyuid(self, source_uids: list[int], dest_uids: list[int]) -> None:
        if not source_uids or not dest_uids:
            return
        payload = f"{self.uidvalidity} {','.join(str(uid) for uid in source_uids)} {','.join(str(uid) for uid in dest_uids)}"
        self.untagged_responses["COPYUID"] = [payload.encode("ascii")]

    def _copy(self, args):
        uid_set, dest = args[0], str(args[1]).strip('"')
        dest_l = dest.lower()
        dest_key = "TRASH" if any(token in dest_l for token in ("trash", "bin", "deleted")) else dest
        next_uid = max((m.uid for m in self.messages), default=0) + 1
        source_uids: list[int] = []
        dest_uids: list[int] = []
        for uid in self._parse_uid_set(uid_set):
            for message in list(self.messages):
                if message.uid == uid and message.folder == self._folder_key():
                    source_uids.append(uid)
                    dest_uids.append(next_uid)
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
        self._rebuild_index()
        self._record_copyuid(source_uids, dest_uids)
        return "OK", [b"COPY"]

    def _move(self, args):
        if not self.supports_move or self.move_returns_no:
            return "NO", [b"MOVE not supported"]
        self._copy(args)
        self._store((args[0], "+FLAGS", r"(\Deleted)"))
        self.messages = [
            m
            for m in self.messages
            if not (m.folder == self._folder_key() and getattr(m, "deleted", False))
        ]
        self._rebuild_index()
        # Real imaplib can leave unrelated FETCH text in the MOVE data.
        return "OK", [b"1 (UID 5 FLAGS (\\Seen))", b"MOVE"]
