"""Sender header decoding, normalization, and size formatting."""

from email_cleanup_tool.backends.imap import parse_header_bytes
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
    assert addr == "(unknown sender)"
    assert isinstance(name, str)
    name_not, addr_not = parse_from_header("not")
    assert addr_not == "(unknown sender)"


def test_parse_header_bytes_stops_at_the_blank_line():
    raw = (
        b"From: Alice <alice@example.com>\r\n"
        b"Subject: Hello\r\n"
        b"\r\n"
        b"From: Evil <evil@example.com>\r\n"
    )
    headers = parse_header_bytes(raw)
    assert headers["from"] == "Alice <alice@example.com>"
    assert headers["subject"] == "Hello"


def test_raw_utf8_addresses_do_not_collapse_to_replacement_chars():
    jose = parse_header_bytes("From: José <josé@example.com>\r\nSubject: Olá\r\n".encode("utf-8"))
    josa = parse_header_bytes("From: Josá <josá@example.com>\r\nSubject: Olá\r\n".encode("utf-8"))
    _name_a, addr_a = parse_from_header(jose["from"])
    _name_b, addr_b = parse_from_header(josa["from"])
    assert addr_a == "josé@example.com"
    assert addr_b == "josá@example.com"
    assert addr_a != addr_b
    assert "\ufffd" not in jose["subject"]
    assert jose["subject"] == "Olá"


def test_mime_encoded_subject_still_decodes_after_raw_utf8_headers():
    raw = b"From: Alice <alice@example.com>\r\nSubject: =?UTF-8?Q?Prize_Office?=\r\n"
    headers = parse_header_bytes(raw)
    assert decode_mime_header(headers["subject"]) == "Prize Office"


def test_from_header_uses_first_valid_address_and_rejects_non_mailboxes():
    _name, addr = parse_from_header("Alice <alice@example.com>, Bob <bob@example.com>")
    assert addr == "alice@example.com"
    _name_bad, addr_bad = parse_from_header("not an address")
    assert addr_bad == "(unknown sender)"


def test_bracketed_address_wins_over_address_like_display_names():
    _name, addr = parse_from_header("News@Site <news@site.com>")
    assert addr == "news@site.com"
    _name_b, addr_b = parse_from_header("Bob [ACME] <bob@x.com>")
    assert addr_b == "bob@x.com"
    _name_c, addr_c = parse_from_header("bob@bank.com <evil@evil.com>")
    assert addr_c == "evil@evil.com"
    _name_d, addr_d = parse_from_header("user@localhost")
    assert addr_d == "user@localhost"


def test_one_latin1_subject_does_not_change_utf8_from():
    raw = "From: José <josé@example.com>\r\nSubject: ".encode("utf-8") + b"caf\xe9\r\n\r\n"
    headers = parse_header_bytes(raw)
    _name, addr = parse_from_header(headers["from"])
    assert addr == "josé@example.com"
    assert "caf" in headers["subject"]


def test_from_parser_ignores_quotes_comments_and_rejects_malformed_headers():
    _name, quoted = parse_from_header('"<x@y.com>" <real@z.com>')
    assert quoted == "real@z.com"
    _name_c, commented = parse_from_header("real@z.com (comment <x@y.com>)")
    assert commented == "real@z.com"
    name_m, multi = parse_from_header("Alice <alice@example.com>, Bob <bob@example.com>")
    assert multi == "alice@example.com"
    assert name_m == "Alice"
    _name_bad, malformed = parse_from_header('Alice <alice@example.com')
    assert malformed == "(unknown sender)"
    _name_q, unclosed = parse_from_header('"Alice <alice@example.com>')
    assert unclosed == "(unknown sender)"


def test_comma_in_display_name_keeps_the_bracketed_mailbox():
    name, addr = parse_from_header("ACME, Inc. <news@acme.com>")
    assert addr == "news@acme.com"
    assert name == "ACME, Inc."
    name_jr, addr_jr = parse_from_header("Bob Smith, Jr. <bob@x.com>")
    assert addr_jr == "bob@x.com"
    assert name_jr == "Bob Smith, Jr."
    name_doe, addr_doe = parse_from_header("Doe, Bob <bob@x.com>")
    assert addr_doe == "bob@x.com"
    assert name_doe == "Doe, Bob"
    _name_plain, plain = parse_from_header("ACME, Inc.")
    assert plain == "(unknown sender)"


def test_comma_separated_mailboxes_and_spoofing_attempts():
    name, addr = parse_from_header("Alice <alice@example.com>, Bob <bob@example.com>")
    assert addr == "alice@example.com"
    assert name == "Alice"
    name_q, quoted = parse_from_header('"x, y" <real@z.com>')
    assert quoted == "real@z.com"
    assert name_q == "x, y"
    _name_two, two = parse_from_header("evil, <bank@bank.com> <evil@evil.com>")
    assert two == "bank@bank.com"
    _name_bare, bare = parse_from_header("bank@bank.com, Name <evil@evil.com>")
    assert bare == "bank@bank.com"
    name_c, commented = parse_from_header("Name (ACME, Inc. <x@y.com>) <news@acme.com>")
    assert commented == "news@acme.com"
    assert "ACME" in name_c or name_c.startswith("Name")
    _name_comment_only, comment_only = parse_from_header("real@z.com (comment, <x@y.com>)")
    assert comment_only == "real@z.com"


def test_encoded_display_name_cannot_spoof_the_mailbox():
    raw = "=?UTF-8?B?QWxpY2UgPGFsaWNlQGV4YW1wbGUuY29tPg==?= <evil@example.com>"
    _name, addr = parse_from_header(raw)
    assert addr == "evil@example.com"


def test_size_formatting_uses_mb_for_totals_and_human_units_for_messages():
    assert format_size_mb(0) == "0 KB"
    assert format_size_mb(512) == "0.5 KB"
    assert format_size_mb(int(0.18 * 1024 * 1024)) == "0.18 MB"
    assert format_size_mb(int(12.45 * 1024 * 1024)) == "12.45 MB"
    assert format_message_size(42 * 1024) == "42.0 KB"
    assert format_message_size(int(1.5 * 1024 * 1024)) == "1.50 MB"
