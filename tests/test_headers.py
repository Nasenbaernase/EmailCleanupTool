"""Sender header decoding, normalization, and size formatting."""

from email_cleanup_tool.headers import (
    decode_mime_header,
    format_message_size,
    format_size_mb,
    normalize_email,
    parse_from_header,
)


def test_normalize_email_lowercases_and_strips():
    assert normalize_email("  Promo@Spammer.com ") == "promo@spammer.com"
    assert normalize_email("<PROMO@DEALS-BLAST.example>") == "promo@deals-blast.example"


def test_parseaddr_groups_mixed_case_and_display_names():
    name_a, email_a = parse_from_header("Deals Blast <Promo@Deals-Blast.example>")
    name_b, email_b = parse_from_header("DEALS BLAST <promo@deals-blast.example>")
    name_c, email_c = parse_from_header("Weekly Deals <PROMO@DEALS-BLAST.example>")
    assert email_a == email_b == email_c == "promo@deals-blast.example"
    assert name_a == "Deals Blast"
    assert name_b == "DEALS BLAST"
    assert name_c == "Weekly Deals"


def test_decode_mime_encoded_display_name():
    raw = "=?UTF-8?B?Q2xpY2tiYWl0IERhaWx5?= <news@clickbait-daily.example>"
    name, addr = parse_from_header(raw)
    assert addr == "news@clickbait-daily.example"
    assert name == "Clickbait Daily"
    assert decode_mime_header("=?UTF-8?Q?Prize_Office?=") == "Prize Office"


def test_malformed_from_header_does_not_raise():
    name, addr = parse_from_header("not-an-address")
    assert addr == "(unknown sender)" or "@" not in addr
    assert isinstance(name, str)


def test_size_formatting_uses_mb_for_totals_and_human_units_for_messages():
    assert format_size_mb(0) == "0 KB"
    assert format_size_mb(512) == "0.5 KB"
    assert format_size_mb(int(0.18 * 1024 * 1024)) == "0.18 MB"
    assert format_size_mb(int(12.45 * 1024 * 1024)) == "12.45 MB"
    assert format_message_size(42 * 1024) == "42.0 KB"
    assert format_message_size(int(1.5 * 1024 * 1024)) == "1.50 MB"
