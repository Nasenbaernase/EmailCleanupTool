"""Offline demo mailbox with realistic spam so every feature works without Gmail."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Callable, Optional, Sequence

from ..headers import parse_from_header, snippet_from_text
from ..models import (
    DeleteMode,
    DeleteResult,
    FolderId,
    IdPage,
    PageCursor,
    PageResult,
    SpamMessage,
)
from .base import CancelCallback, ProgressCallback, SpamBackend


def _dt(days_ago: int, hour: int = 9, minute: int = 0) -> datetime:
    base = datetime(2026, 12, 20, hour, minute, tzinfo=timezone.utc)
    return base - timedelta(days=days_ago)


# Raw From headers intentionally mix casing and display names for the same address.
_SPAM_RAW: list[dict] = [
    # deals-blast — mixed case + two display names
    {"id": "s01", "from": "Deals Blast <Promo@Deals-Blast.example>", "subject": "FLASH SALE: 90% off today only", "days": 0, "size": 42_800, "body": "Huge weekend markdowns on electronics. Click to claim your coupon before midnight."},
    {"id": "s02", "from": "DEALS BLAST <promo@deals-blast.example>", "subject": "You left items in your cart", "days": 1, "size": 38_200, "body": "Your cart is waiting. Complete checkout now and get free shipping."},
    {"id": "s03", "from": "Deals Blast <PROMO@DEALS-BLAST.example>", "subject": "Member pricing unlocked", "days": 2, "size": 51_040, "body": "A private storewide code is reserved for you for the next 3 hours."},
    {"id": "s04", "from": "Weekly Deals <promo@deals-blast.example>", "subject": "Last chance: extra 20% off", "days": 4, "size": 29_600, "body": "Stack this extra 20 percent on already reduced clearance items."},
    {"id": "s05", "from": "Deals Blast <promo@deals-blast.example>", "subject": "Price drop on items you viewed", "days": 6, "size": 33_900, "body": "The headphones you viewed just dropped in price. Limited stock remains."},
    {"id": "s06", "from": "promo@deals-blast.example", "subject": "Your exclusive coupon expires tonight", "days": 8, "size": 18_400, "body": "Use code SAVEBIG at checkout. This coupon cannot be combined with other offers."},
    # lottery
    {"id": "s07", "from": "International Prize Desk <Winner@Lottery-Now.example>", "subject": "Congratulations! You have won $1,000,000", "days": 0, "size": 64_200, "body": "Your email was selected in our international raffle. Reply with your full name and phone number."},
    {"id": "s08", "from": "Prize Claims <winner@lottery-now.example>", "subject": "Unclaimed prize notification", "days": 1, "size": 58_100, "body": "We attempted to reach you. Claim reference LN-44821 is still pending."},
    {"id": "s09", "from": "International Prize Desk <winner@lottery-now.example>", "subject": "Final reminder: claim your award", "days": 3, "size": 61_750, "body": "Failure to respond in 48 hours will forfeit the award to the next winner."},
    {"id": "s10", "from": "=?UTF-8?Q?Prize_Office?= <WINNER@LOTTERY-NOW.example>", "subject": "Ticket confirmation attached", "days": 5, "size": 120_400, "body": "Please find your winning ticket confirmation. Processing fee details are enclosed."},
    {"id": "s11", "from": "Prize Claims <winner@lottery-now.example>", "subject": "Wire transfer instructions", "days": 7, "size": 44_000, "body": "To release funds we need a small processing payment. Use the attached form."},
    # crypto
    {"id": "s12", "from": "Crypto Signals Pro <noreply@crypto-signals.example>", "subject": "BTC breakout alert — act now", "days": 0, "size": 22_150, "body": "Our model flagged a breakout. Join the VIP channel for entry and exit targets."},
    {"id": "s13", "from": "Signals Desk <noreply@crypto-signals.example>", "subject": "3 coins ready to 10x this week", "days": 2, "size": 27_880, "body": "Limited seats remain in the premium signals group. Unsubscribe anytime."},
    {"id": "s14", "from": "Crypto Signals Pro <NOREPLY@CRYPTO-SIGNALS.example>", "subject": "Your portfolio is underperforming", "days": 4, "size": 19_640, "body": "See how members averaged double-digit weekly gains with automated alerts."},
    {"id": "s15", "from": "noreply@crypto-signals.example", "subject": "Webinar tonight: passive crypto income", "days": 9, "size": 16_200, "body": "Reserve a seat for tonight's live session. Replay available for 24 hours."},
    # shop spam
    {"id": "s16", "from": "MegaMart Offers <Offers@Shop-Spam.example>", "subject": "You have been selected for a gift card", "days": 1, "size": 73_500, "body": "Complete a short survey to receive a $500 gift card. Offer valid today."},
    {"id": "s17", "from": "MegaMart <offers@shop-spam.example>", "subject": "Clearance warehouse event", "days": 3, "size": 88_900, "body": "Overstock furniture and appliances marked down. Pickup available this weekend."},
    {"id": "s18", "from": "MegaMart Offers <offers@shop-spam.example>", "subject": "Rewards points are about to expire", "days": 5, "size": 24_300, "body": "You have 1,250 unused points. Redeem them before Sunday night."},
    {"id": "s19", "from": "Shop Spam Rewards <OFFERS@SHOP-SPAM.example>", "subject": "Free shipping on your next order", "days": 10, "size": 21_050, "body": "No minimum purchase required. Code FREESHIP applies automatically."},
    # phish
    {"id": "s20", "from": "Account Security <Admin@Phish-Bank.example>", "subject": "Unusual sign-in detected on your account", "days": 0, "size": 14_800, "body": "We blocked a login from a new device. Verify your identity using the secure link."},
    {"id": "s21", "from": "Phish Bank Security <admin@phish-bank.example>", "subject": "Your account will be locked in 24 hours", "days": 1, "size": 15_600, "body": "Update your billing information immediately to avoid suspension."},
    {"id": "s22", "from": "Account Security <admin@phish-bank.example>", "subject": "Confirm your recent transaction", "days": 2, "size": 17_250, "body": "A payment of $842.19 is pending. If this was not you, cancel it here."},
    # clickbait
    {"id": "s23", "from": "Clickbait Daily <News@Clickbait-Daily.example>", "subject": "Doctors hate this one trick", "days": 1, "size": 210_000, "body": "A simple morning habit is surprising health experts. Read the full story."},
    {"id": "s24", "from": "Daily Buzz <news@clickbait-daily.example>", "subject": "You won't believe what happened next", "days": 2, "size": 185_400, "body": "A celebrity encounter left fans speechless. Photos inside."},
    {"id": "s25", "from": "Clickbait Daily <news@clickbait-daily.example>", "subject": "Top 12 foods to avoid after 40", "days": 6, "size": 240_800, "body": "Number 7 is probably already in your kitchen. Full list inside."},
    {"id": "s26", "from": "=?UTF-8?B?Q2xpY2tiYWl0IERhaWx5?= <news@clickbait-daily.example>", "subject": "Local mom discovers savings loophole", "days": 11, "size": 198_300, "body": "Banks are not advertising this. See how she cut her bills in half."},
    # weight loss
    {"id": "s27", "from": "Miracle Slim <Hello@Weight-Loss-Miracle.example>", "subject": "Drop 15 pounds without exercise", "days": 2, "size": 96_700, "body": "A natural formula is selling out. Order a trial bottle while supplies last."},
    {"id": "s28", "from": "Slim Team <hello@weight-loss-miracle.example>", "subject": "Your free trial is reserved", "days": 4, "size": 54_200, "body": "We held a bottle in your name. Confirm shipping in the next 12 hours."},
    {"id": "s29", "from": "Miracle Slim <hello@weight-loss-miracle.example>", "subject": "Before and after photos inside", "days": 8, "size": 820_000, "body": "See real customer photos. Results vary. Limited-time buy-two-get-one offer."},
    # invoices
    {"id": "s30", "from": "Billing Department <Support@Fake-Invoice.example>", "subject": "Invoice INV-20441 is overdue", "days": 0, "size": 312_400, "body": "Please find the attached invoice. Remit payment today to avoid late fees."},
    {"id": "s31", "from": "Accounts Receivable <support@fake-invoice.example>", "subject": "Payment receipt requested", "days": 3, "size": 276_100, "body": "Our records show an outstanding balance. Reply with proof of payment."},
    {"id": "s32", "from": "Billing Department <support@fake-invoice.example>", "subject": "Updated invoice for your review", "days": 7, "size": 298_750, "body": "The attached PDF contains revised line items. Contact billing with questions."},
    # seo
    {"id": "s33", "from": "Rank Boost SEO <Info@Seo-Rank-Boost.example>", "subject": "Your website is invisible on Google", "days": 1, "size": 12_400, "body": "We audited your domain and found 37 ranking issues. Book a free consult."},
    {"id": "s34", "from": "SEO Outreach <info@seo-rank-boost.example>", "subject": "Guaranteed first-page rankings", "days": 5, "size": 11_800, "body": "Our agency can place your keywords on page one within 30 days."},
    {"id": "s35", "from": "Rank Boost SEO <info@seo-rank-boost.example>", "subject": "Competitor outranking you for 9 terms", "days": 12, "size": 13_050, "body": "A rival site captured traffic that used to be yours. See the keyword gap report."},
    # gift cards
    {"id": "s36", "from": "Rewards Center <Contact@Free-Gift-Cards.example>", "subject": "Claim your complimentary gift card", "days": 2, "size": 8_900, "body": "You are eligible for a reward. Confirm your mailing address to receive it."},
    {"id": "s37", "from": "Gift Card Desk <contact@free-gift-cards.example>", "subject": "Reminder: unclaimed reward", "days": 6, "size": 9_450, "body": "Your reward is still waiting. This reminder is the last we will send."},
    {"id": "s38", "from": "Rewards Center <contact@free-gift-cards.example>", "subject": "Survey invitation: 2 minutes", "days": 9, "size": 10_200, "body": "Tell us about your shopping habits and receive a digital gift card."},
]

_INBOX_RAW: list[dict] = [
    {"id": "i01", "from": "Deals Blast <Promo@Deals-Blast.example>", "subject": "Inbox copy: weekend flash sale", "days": 0, "size": 41_200, "body": "This promotional message landed in the Inbox instead of Spam."},
    {"id": "i02", "from": "Deals Blast <promo@deals-blast.example>", "subject": "Inbox copy: cart reminder", "days": 1, "size": 36_800, "body": "Another deals-blast message that skipped the spam filter."},
    {"id": "i03", "from": "Account Security <admin@phish-bank.example>", "subject": "Inbox copy: verify your account", "days": 0, "size": 15_100, "body": "A phishing-style message sitting in the Inbox."},
    {"id": "i04", "from": "Priya Shah <priya.shah@example.com>", "subject": "Lunch next Thursday?", "days": 1, "size": 6_400, "body": "Are you free Thursday around noon? Happy to come to your office."},
    {"id": "i05", "from": "Priya Shah <priya.shah@example.com>", "subject": "Notes from yesterday's review", "days": 2, "size": 18_900, "body": "I attached the action items. Let me know if I missed anything."},
    {"id": "i06", "from": "Build Bot <ci@example.com>", "subject": "Build #1842 succeeded", "days": 0, "size": 4_200, "body": "All checks passed on main. Duration 6m 12s."},
    {"id": "i07", "from": "MegaMart Offers <offers@shop-spam.example>", "subject": "Inbox copy: gift card survey", "days": 3, "size": 70_100, "body": "Promotional survey that was delivered to the Inbox."},
    {"id": "i08", "from": "Alex Rivera <alex.rivera@example.com>", "subject": "Q4 planning draft", "days": 4, "size": 52_300, "body": "Sharing the draft plan. Comments welcome before Friday."},
]


def _materialize(raw_items: list[dict]) -> list[SpamMessage]:
    messages: list[SpamMessage] = []
    for item in raw_items:
        display, email_addr = parse_from_header(item["from"])
        date = _dt(int(item["days"]), hour=8 + (int(item["id"][1:]) % 10), minute=int(item["id"][1:]) % 60)
        body = item["body"]
        messages.append(
            SpamMessage(
                msg_id=item["id"],
                sender_email=email_addr,
                display_name=display,
                subject=item["subject"],
                date=date,
                date_raw=date.strftime("%a, %d %b %Y %H:%M:%S +0000"),
                from_raw=item["from"],
                snippet=snippet_from_text(body),
                body=body,
                body_loaded=False,
                size_bytes=int(item["size"]),
            )
        )
    messages.sort(key=lambda m: m.timestamp, reverse=True)
    return messages


class DemoBackend(SpamBackend):
    """In-memory mailbox used to try every feature without signing in to Gmail."""

    name = "Demo Mode"

    def __init__(
        self,
        spam_messages: Optional[list[SpamMessage]] = None,
        inbox_messages: Optional[list[SpamMessage]] = None,
    ) -> None:
        self._connected = False
        self._folders: dict[FolderId, list[SpamMessage]] = {
            FolderId.SPAM: list(spam_messages) if spam_messages is not None else _materialize(_SPAM_RAW),
            FolderId.INBOX: list(inbox_messages) if inbox_messages is not None else _materialize(_INBOX_RAW),
        }
        self._bodies: dict[str, str] = {}
        for folder_messages in self._folders.values():
            for message in folder_messages:
                self._bodies[message.msg_id] = message.body or message.snippet
                message.body = ""
                message.body_loaded = False

    def connect(self) -> None:
        self._connected = True

    def disconnect(self) -> None:
        self._connected = False

    def is_connected(self) -> bool:
        return self._connected

    def account_key(self) -> str:
        return "demo"

    def account_label(self) -> str:
        return "Demo mailbox (offline)"

    def _require(self) -> None:
        if not self._connected:
            raise RuntimeError("Demo backend is not connected")

    def _sorted(self, folder: FolderId) -> list[SpamMessage]:
        items = list(self._folders[folder])
        items.sort(key=lambda m: m.timestamp, reverse=True)
        return items

    def fetch_page(
        self,
        folder: FolderId,
        page_size: int,
        cursor: Optional[PageCursor] = None,
        progress: Optional[ProgressCallback] = None,
        cancelled: Optional[CancelCallback] = None,
        newer_than_uid: Optional[str] = None,
        skip_ids: Optional[set[str]] = None,
        on_messages: Optional[Callable[[Sequence[SpamMessage]], None]] = None,
    ) -> PageResult:
        self._require()
        items = self._sorted(folder)
        if newer_than_uid:
            known_index = next((i for i, m in enumerate(items) if m.msg_id == newer_than_uid), None)
            if known_index is not None:
                items = items[:known_index]
            offset = 0
        else:
            offset = cursor.offset if cursor else 0
        page_size = max(1, int(page_size))
        page = items[offset : offset + page_size]
        loaded = 0
        delivered: list[SpamMessage] = []
        cached = set(skip_ids or [])
        for message in page:
            if cancelled and cancelled():
                break
            if message.msg_id in cached:
                loaded += 1
                continue
            item = SpamMessage(
                msg_id=message.msg_id,
                sender_email=message.sender_email,
                display_name=message.display_name,
                subject=message.subject,
                date=message.date,
                date_raw=message.date_raw,
                from_raw=message.from_raw,
                snippet="",
                body="",
                body_loaded=False,
                size_bytes=message.size_bytes,
            )
            delivered.append(item)
            loaded += 1
            if on_messages:
                on_messages([item])
            if progress:
                progress(f"Loaded {offset + loaded} / {len(items)}...", offset + loaded, len(items))
        consumed = loaded if (cancelled and cancelled()) else len(page)
        next_offset = offset + consumed
        complete = next_offset >= len(items) or bool(newer_than_uid)
        newest = items[0].msg_id if items else (cursor.newest_uid if cursor else None)
        oldest = page[consumed - 1].msg_id if consumed else (cursor.oldest_uid if cursor else None)
        return PageResult(
            messages=delivered,
            cursor=PageCursor(
                token=str(next_offset),
                oldest_uid=oldest,
                newest_uid=newest,
                offset=next_offset,
                complete=complete and not (cancelled and cancelled()),
            ),
            estimated_total=len(self._folders[folder]),
            fetched_count=len(delivered),
        )

    def get_message_body(self, folder: FolderId, msg_id: str) -> str:
        self._require()
        return self._bodies.get(msg_id, "")

    def folder_uidvalidity(self, folder: FolderId) -> str:
        self._require()
        return "1"

    def existing_uids(self, folder: FolderId, msg_ids: Sequence[str]) -> set[str]:
        self._require()
        present = {message.msg_id for message in self._folders[folder]}
        return {str(msg_id) for msg_id in msg_ids if str(msg_id) in present}

    def fetch_headers_for_uids(self, folder: FolderId, msg_ids: Sequence[str]) -> list[SpamMessage]:
        self._require()
        wanted = {str(msg_id) for msg_id in msg_ids}
        return [message for message in self._folders[folder] if message.msg_id in wanted]

    def search_uids_in_range(self, folder: FolderId, low: int, high: int) -> set[int]:
        self._require()
        found: set[int] = set()
        for message in self._folders[folder]:
            if str(message.msg_id).isdigit():
                uid = int(message.msg_id)
                if int(low) <= uid <= int(high):
                    found.add(uid)
        return found

    def search_from_query(
        self,
        folder: FolderId,
        query: str,
        progress: Optional[ProgressCallback] = None,
        cancelled: Optional[CancelCallback] = None,
        on_messages: Optional[Callable[[Sequence[SpamMessage]], None]] = None,
        skip_ids: Optional[set[str]] = None,
    ) -> list[SpamMessage]:
        self._require()
        needle = (query or "").strip().casefold()
        if not needle:
            return []
        cached = set(skip_ids or [])
        matches: list[SpamMessage] = []
        items = self._sorted(folder)
        total = len(items)
        scanned = 0
        for message in items:
            if cancelled and cancelled():
                break
            scanned += 1
            haystack = " ".join(
                [
                    message.sender_email or "",
                    message.display_name or "",
                    message.from_raw or "",
                ]
            ).casefold()
            if needle in haystack:
                item = SpamMessage(
                    msg_id=message.msg_id,
                    sender_email=message.sender_email,
                    display_name=message.display_name,
                    subject=message.subject,
                    date=message.date,
                    date_raw=message.date_raw,
                    from_raw=message.from_raw,
                    snippet="",
                    body="",
                    body_loaded=False,
                    size_bytes=message.size_bytes,
                )
                matches.append(item)
                if on_messages and item.msg_id not in cached:
                    on_messages([item])
            if progress:
                progress(f"Loaded {scanned} / {total}...", scanned, total)
        return matches

    def search_sender_ids(
        self,
        folder: FolderId,
        sender_email: str,
        page_size: int = 500,
        cursor: Optional[PageCursor] = None,
        cancelled: Optional[CancelCallback] = None,
    ) -> IdPage:
        self._require()
        needle = (sender_email or "").strip().lower()
        matches = [m.msg_id for m in self._sorted(folder) if m.sender_email == needle]
        offset = cursor.offset if cursor else 0
        page = matches[offset : offset + max(1, page_size)]
        if cancelled and cancelled():
            page = []
        next_offset = offset + len(page)
        return IdPage(
            ids=page,
            cursor=PageCursor(offset=next_offset, token=str(next_offset), complete=next_offset >= len(matches)),
            estimated_total=len(matches),
        )

    def delete_ids(
        self,
        folder: FolderId,
        msg_ids: Sequence[str],
        mode: DeleteMode,
        progress: Optional[ProgressCallback] = None,
        cancelled: Optional[CancelCallback] = None,
        expected_uidvalidity: str = "",
    ) -> DeleteResult:
        self._require()
        if expected_uidvalidity and expected_uidvalidity != self.folder_uidvalidity(folder):
            raise RuntimeError(
                "The folder's UIDVALIDITY changed or could not be verified. "
                "Refresh the folder before deleting so stale message ids are not used."
            )
        wanted = list(dict.fromkeys(msg_ids))
        result = DeleteResult(requested=len(wanted))
        remaining: list[SpamMessage] = []
        remove = set(wanted)
        deleted_ids: list[str] = []
        freed = 0
        processed = 0
        for message in self._folders[folder]:
            if cancelled and cancelled():
                remaining.append(message)
                continue
            if message.msg_id in remove:
                deleted_ids.append(message.msg_id)
                freed += int(message.size_bytes or 0)
                processed += 1
                if progress:
                    progress(f"Deleted {processed} / {len(wanted)}...", processed, len(wanted))
            else:
                remaining.append(message)
        missing = [msg_id for msg_id in wanted if msg_id not in deleted_ids]
        if missing and not (cancelled and cancelled()):
            result.errors.append(f"{len(missing)} message(s) were not found in {folder.label}")
        self._folders[folder] = remaining
        result.deleted = len(deleted_ids)
        result.deleted_ids = deleted_ids
        result.freed_bytes = freed
        _ = mode  # Demo treats trash and permanent the same: remove from the folder.
        return result
