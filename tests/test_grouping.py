"""Sender aggregation: counts, MB/byte totals, sorting, and filtering."""

from datetime import datetime, timezone

from email_cleanup_tool.grouping import (
    filter_messages,
    filter_senders,
    group_messages_by_sender,
    sort_messages,
    sort_senders,
)
from email_cleanup_tool.models import SortKey, SpamMessage


def _msg(msg_id, email, name, subject, day, size):
    return SpamMessage(
        msg_id=msg_id,
        sender_email=email,
        display_name=name,
        subject=subject,
        date=datetime(2026, 12, day, tzinfo=timezone.utc),
        size_bytes=size,
    )


MESSAGES = [
    _msg("1", "promo@deals-blast.example", "Deals Blast", "Sale", 20, 1000),
    _msg("2", "promo@deals-blast.example", "Weekly Deals", "Cart", 18, 2000),
    _msg("3", "winner@lottery-now.example", "Prize Desk", "You won", 19, 50_000),
    _msg("4", "news@clickbait-daily.example", "Clickbait Daily", "Doctors hate this", 17, 10_000),
]


def test_grouping_counts_and_sums_size_bytes():
    groups = {g.email: g for g in group_messages_by_sender(MESSAGES)}
    deals = groups["promo@deals-blast.example"]
    assert deals.count == 2
    assert deals.size_bytes == 3000
    assert "Deals Blast" in deals.display_names
    assert "Weekly Deals" in deals.display_names
    assert groups["winner@lottery-now.example"].size_bytes == 50_000


def test_sort_by_count_size_date_and_name():
    groups = group_messages_by_sender(MESSAGES)
    by_count = sort_senders(groups, SortKey.COUNT_DESC)
    assert by_count[0].email == "promo@deals-blast.example"
    by_size = sort_senders(groups, SortKey.SIZE_DESC)
    assert by_size[0].email == "winner@lottery-now.example"
    by_date = sort_senders(groups, SortKey.DATE_DESC)
    assert by_date[0].email == "promo@deals-blast.example"
    by_name = sort_senders(groups, SortKey.SENDER_ASC)
    assert by_name[0].display_name.lower() <= by_name[-1].display_name.lower()


def test_filter_matches_email_display_name_or_subject():
    groups = group_messages_by_sender(MESSAGES)
    subjects = {
        "promo@deals-blast.example": ["Sale", "Cart"],
        "winner@lottery-now.example": ["You won"],
        "news@clickbait-daily.example": ["Doctors hate this"],
    }
    assert [g.email for g in filter_senders(groups, "weekly", subjects)] == [
        "promo@deals-blast.example"
    ]
    assert [g.email for g in filter_senders(groups, "lottery", subjects)] == [
        "winner@lottery-now.example"
    ]
    assert [g.email for g in filter_senders(groups, "doctors", subjects)] == [
        "news@clickbait-daily.example"
    ]


def test_message_filter_and_size_sort():
    filtered = filter_messages(MESSAGES, "cart")
    assert [m.msg_id for m in filtered] == ["2"]
    by_size = sort_messages(MESSAGES, "size", descending=True)
    assert by_size[0].msg_id == "3"
