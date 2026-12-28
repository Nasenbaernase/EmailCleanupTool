# Architecture

Email Cleanup Tool is a local Tkinter desktop app. All mailbox access goes through a small backend interface so Demo, IMAP, and Gmail API share one GUI and one controller.

![Email Cleanup Tool architecture diagram](email-cleanup-tool-architecture.png)

## Module layout

| Path | Role |
| --- | --- |
| `email_cleanup_tool/__main__.py` | `python -m email_cleanup_tool` entry |
| `email_cleanup_tool/cli.py` | GUI launch and `--preload` CLI |
| `email_cleanup_tool/ui/app.py` | Three-pane mail-client window |
| `email_cleanup_tool/ui/dialogs.py` | Connect dialog, delete confirmation |
| `email_cleanup_tool/controller.py` | Paging, cache, filter/sort, deletion |
| `email_cleanup_tool/cache.py` | SQLite header cache + resume cursors |
| `email_cleanup_tool/headers.py` | MIME decode, address normalize, MB/KB format |
| `email_cleanup_tool/grouping.py` | Sender aggregation, filter, sort |
| `email_cleanup_tool/queries.py` | Gmail `q=` / IMAP `FROM` / batch chunking |
| `email_cleanup_tool/backends/base.py` | `SpamBackend` abstract interface |
| `email_cleanup_tool/backends/demo.py` | Offline mock mailbox |
| `email_cleanup_tool/backends/imap.py` | Generic IMAP backend for any host |
| `email_cleanup_tool/backends/imap_gmail.py` | Backwards-compatible `ImapGmailBackend` alias |
| `email_cleanup_tool/backends/gmail_api.py` | Optional OAuth Gmail API backend |
| `packaging/email_cleanup_tool.spec` | PyInstaller windowed Windows `.exe` |
| `scripts/build_windows_exe.bat` | One-step Windows build script |

## Backend abstraction

`SpamBackend` requires:

- `connect` / `disconnect`
- `fetch_page` — header-only page, newest first
- `get_message_body` — lazy plain-text body
- `search_sender_ids` — server-side sender search
- `delete_ids` — Trash or permanent delete

The GUI never imports `imaplib` or the Google client. Missing OAuth packages raise `MissingOAuthDependencies` with install instructions; Demo and IMAP keep working.

`ImapBackend` accepts host, port, SSL/TLS or STARTTLS, username, and password. `account_key()` is `imap:<host>:<username>` so caches from different servers never collide. Folders are discovered from RFC 6154 SPECIAL-USE flags, then common provider names, with optional manual Spam/Trash overrides.

## Large-mailbox design

A 500,000-message Inbox is never downloaded in one shot.

The default folder is **Inbox**. Spam remains selectable in the toolbar dropdown and with CLI `--folder SPAM`.

1. **Header count** defaults to 1000. The toolbar Headers box + OK stores any positive integer; OK does not download. Refresh then loads up to that many headers.
2. **Gmail API** lists IDs with `labelIds=["SPAM"]` or `["INBOX"]` and `pageToken`, then fetches metadata (`From`, `Subject`, `Date`, `sizeEstimate`) in batches. `messages.list` accepts at most 500 IDs per call, so a header count above 500 is collected across several list pages.
3. **IMAP** searches UIDs, walks newest-to-oldest, and `UID FETCH`es `RFC822.SIZE` plus `HEADER.FIELDS (FROM SUBJECT DATE)` in chunks.
4. **Load More** resumes from the saved cursor. **Stop / Cancel** sets a threading event; the current page is still written to SQLite.
5. **Bodies** stay on the server until a message is selected in the reading pane.
6. **Sender wipe across the whole folder** uses Gmail `q="from:<email>"` scoped to the active label, or IMAP `UID SEARCH FROM "<email>"`, then deletes in chunks (Gmail 1,000 IDs; IMAP 100 UIDs).

Sender totals and the status bar show **megabytes**. Individual messages show KB or MB. SQLite keeps exact `size_bytes` so sorting and sums stay accurate.

## SQLite header cache

Default path is a user-local data directory (`headers.sqlite`), never the git tree.

Tables:

- `messages(account_key, folder, msg_id, sender_email, display_name, subject, date_iso, timestamp, size_bytes)`
- `sync_state` — resume cursor (`next_page_token` / oldest UID), indexed count, estimate, last sync, complete flag

On connect, the GUI paints cached distinct senders immediately, then the user can Refresh, Load More, or Pre-load. Deletes remove the matching `msg_id` rows so counts and MB totals drop at once.

`--preload` uses the same cache and checkpoints on Ctrl+C.

## Threading model

- Tk runs on the main thread only.
- Connect, page fetch, pre-load, body download, search, and delete run on daemon worker threads.
- Workers push `progress` / `done` / `error` tuples onto a queue.
- `SpamCleanerApp._poll_queue` drains that queue with `root.after` and updates widgets.
- A `threading.Event` implements Stop / Cancel.
- The SQLite cache uses `check_same_thread=False` plus a re-entrant lock.

## Safety guards

- Password fields are masked. Passwords and tokens are never logged.
- `credentials.json`, `token.json`, and `*.sqlite` are gitignored.
- Deletion always asks for confirmation with sender list, exact count, total MB, and Trash vs permanent.
- Permanent delete is labeled irreversible.
- Demo Mode lets the user rehearse the flow with no mailbox access.
- Header parsing uses `email.utils.parseaddr` and `email.header.decode_header`; malformed headers do not crash the UI.
- Addresses are lowercased so mixed-case aliases group together.
