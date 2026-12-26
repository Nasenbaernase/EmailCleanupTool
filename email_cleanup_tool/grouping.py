"""Sender grouping, live filtering, and sorting.

Grouping always keys on the normalized email address. Display names may
vary for the same address; the most recent non-empty name is shown, and
every distinct name remains searchable.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Iterable, Optional, Sequence

from .headers import format_display_date, format_size_mb
from .models import SenderGroup, SortKey, SpamMessage


def group_messages_by_sender(messages: Sequence[SpamMessage]) -> list[SenderGroup]:
    buckets: dict[str, list[SpamMessage]] = defaultdict(list)
    for message in messages:
        buckets[message.sender_email].append(message)

    groups: list[SenderGroup] = []
    for email, items in buckets.items():
        names: list[str] = []
        seen: set[str] = set()
        latest: Optional[datetime] = None
        latest_ts = 0.0
        primary_name = ""
        total_size = 0
        for item in items:
            name = (item.display_name or "").strip()
            if name and name.lower() not in seen:
                seen.add(name.lower())
                names.append(name)
            ts = item.timestamp
            total_size += int(item.size_bytes or 0)
            if ts >= latest_ts:
                latest_ts = ts
                latest = item.date
                if name:
                    primary_name = name
        if not primary_name and names:
            primary_name = names[0]
        groups.append(
            SenderGroup(
                email=email,
                display_name=primary_name,
                display_names=names,
                count=len(items),
                latest_date=latest,
                latest_timestamp=latest_ts,
                size_bytes=total_size,
            )
        )
    return groups


def sender_matches_query(group: SenderGroup, query: str, subjects: Iterable[str] = ()) -> bool:
    needle = (query or "").strip().lower()
    if not needle:
        return True
    haystacks = [group.email, group.display_name, *group.display_names, *subjects]
    return any(needle in (value or "").lower() for value in haystacks)


def filter_senders(
    groups: Sequence[SenderGroup],
    query: str,
    subjects_by_sender: Optional[dict[str, Sequence[str]]] = None,
) -> list[SenderGroup]:
    subjects_by_sender = subjects_by_sender or {}
    return [
        group
        for group in groups
        if sender_matches_query(group, query, subjects_by_sender.get(group.email, ()))
    ]


def sort_senders(groups: Sequence[SenderGroup], sort_key: SortKey | str) -> list[SenderGroup]:
    key = SortKey(sort_key) if not isinstance(sort_key, SortKey) else sort_key
    items = list(groups)
    if key is SortKey.COUNT_DESC:
        items.sort(key=lambda g: (-g.count, g.email))
    elif key is SortKey.SIZE_DESC:
        items.sort(key=lambda g: (-g.size_bytes, -g.count, g.email))
    elif key is SortKey.DATE_DESC:
        items.sort(key=lambda g: (-g.latest_timestamp, g.email))
    else:
        items.sort(key=lambda g: ((g.display_name or g.email).lower(), g.email))
    return items


def filter_messages(messages: Sequence[SpamMessage], query: str) -> list[SpamMessage]:
    needle = (query or "").strip().lower()
    if not needle:
        return list(messages)
    result = []
    for message in messages:
        blob = " ".join(
            [
                message.sender_email,
                message.display_name,
                message.subject,
            ]
        ).lower()
        if needle in blob:
            result.append(message)
    return result


def sort_messages(
    messages: Sequence[SpamMessage],
    column: str = "date",
    descending: bool = True,
) -> list[SpamMessage]:
    items = list(messages)
    column = (column or "date").lower()
    if column == "subject":
        items.sort(key=lambda m: (m.subject or "").lower(), reverse=descending)
    elif column in {"from", "sender"}:
        items.sort(
            key=lambda m: ((m.display_name or m.sender_email).lower(), m.sender_email),
            reverse=descending,
        )
    elif column in {"size", "size_bytes"}:
        items.sort(key=lambda m: int(m.size_bytes or 0), reverse=descending)
    else:
        items.sort(key=lambda m: m.timestamp, reverse=descending)
    return items


def sender_label(group: SenderGroup) -> str:
    name = group.display_name or group.email
    return f"{name}  ({group.count})"


def format_sender_row(group: SenderGroup) -> tuple[str, str, str, str, str]:
    return (
        group.email,
        group.display_name,
        str(group.count),
        format_size_mb(group.size_bytes),
        format_display_date(group.latest_date),
    )
