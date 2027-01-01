# Architecture

Email Cleanup Tool is a local Tkinter desktop app. All mailbox access goes through a small backend interface so Demo, generic IMAP, and Gmail Google sign-in share one GUI and one controller.

![Email Cleanup Tool architecture diagram](email-cleanup-tool-architecture.png)

The diagram shows the current design: Demo, generic IMAP, and Gmail IMAP with Google sign-in. The Gmail path is `imap.gmail.com` with OAuth 2.0 and SASL XOAUTH2.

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
| `email_cleanup_tool/queries.py` | IMAP `FROM` search / batch chunking |
| `email_cleanup_tool/oauth.py` | Desktop OAuth, token refresh, XOAUTH2 helpers |
| `email_cleanup_tool/settings.py` | Last-account file next to the cache; optional keyring |
| `email_cleanup_tool/backends/base.py` | `SpamBackend` abstract interface |
| `email_cleanup_tool/backends/demo.py` | Offline mock mailbox |
| `email_cleanup_tool/backends/imap.py` | Generic IMAP backend for any host |
| `email_cleanup_tool/backends/imap_gmail.py` | Backwards-compatible `ImapGmailBackend` alias |
| `email_cleanup_tool/backends/gmail_imap.py` | Gmail IMAP + Google sign-in (XOAUTH2) |
| `packaging/email_cleanup_tool.spec` | PyInstaller windowed Windows `.exe` |
| `scripts/build_windows_exe.bat` | One-step Windows build script |

## Backend abstraction

`SpamBackend` requires:

- `connect` / `disconnect`
- `fetch_page` — header-only page, newest first
- `get_message_body` — lazy plain-text body
- `search_sender_ids` — server-side sender search
- `delete_ids` — Trash or permanent delete

The GUI never imports `imaplib` or the Google client. Missing OAuth packages raise `MissingOAuthDependencies` with install instructions; Demo and password IMAP keep working.

`ImapBackend` accepts host, port, SSL/TLS or STARTTLS, username, and password. `account_key()` is `imap:<host>:<username>` so caches from different servers never collide. Folders are discovered from RFC 6154 SPECIAL-USE flags, then common provider names, with optional manual Spam/Trash overrides.

`GmailImapOAuthBackend` subclasses `ImapBackend`. It signs in with a Desktop OAuth client, stores `token-imap.json` (never the old `token.json`), refreshes the access token, and authenticates with `AUTHENTICATE XOAUTH2`. The Gmail address comes from OpenID Connect, not the Gmail REST API. Cache keys stay `imap:imap.gmail.com:<email>`, so leftover `gmail-api:` rows from the retired REST mode are ignored and cannot be deleted as IMAP UIDs.

## Large-mailbox design

A 500,000-message Inbox is never downloaded in one shot.

The default folder is **Inbox**. Spam remains selectable in the toolbar dropdown and with CLI `--folder SPAM`.

1. **Header count** defaults to 1000. The toolbar Headers box + OK stores any positive integer; OK does not download. Refresh then loads up to that many headers.
2. **IMAP / Gmail Google sign-in** selects the folder, then loads the newest page with sequence `FETCH` of the last N messages, in chunks of 400, so a 500,000-message mailbox does not need `UID SEARCH ALL` for the first page. Later pages search a bounded UID window older than the saved oldest UID and grow that window only when UIDs are sparse. Headers are fetched in chunks of 400 with `RFC822.SIZE` and `BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)]`. Consecutive UIDs are collapsed into ranges.
3. **Dropped connections** reconnect and retry the current command. Gmail IMAP OAuth sessions last about as long as the access token (usually an hour); the backend refreshes the token and signs in again.
4. **Load More** resumes from the saved cursor. **Stop / Cancel** sets a threading event. Headers are written to SQLite as each chunk arrives, and resume skips UIDs already cached without skipping unfetched messages or marking the folder complete early.
5. **Bodies** stay on the server until a message is selected in the reading pane.
6. **Sender wipe across the whole folder** uses IMAP `UID SEARCH FROM` only as a candidate list. Each candidate's From header is fetched and kept only when the parsed address exactly matches the selected sender. Those headers, including `RFC822.SIZE`, are saved into the cache so Delete ALL can show the real MB total. Deletes use `UID MOVE` or `UID EXPUNGE`, never a folder-wide `EXPUNGE`. **Move to Trash** is the default. If no Trash folder is found, the delete stops and asks for a Trash folder name. Messages checked as Keep are removed from the delete list and are never deleted.
7. **Find sender on server** searches IMAP `FROM` (Gmail may use `X-GM-RAW from:`) and caches only the matching headers. The folder resume cursor and complete flag stay unchanged so later paging cannot skip a gap.
8. **Last account** is stored next to the cache in `last_account.json` (mode 0600 where supported). Passwords are not written there. On startup the GUI paints that account's cached mail, then reconnects Demo automatically and Gmail when a saved token can be reused.

Sender totals and the status bar show **megabytes**. Individual messages show KB or MB. SQLite keeps exact `size_bytes` so sorting and sums stay accurate.

## SQLite header cache

Default path is a user-local data directory (`headers.sqlite`), never the git tree.

Tables:

- `messages(account_key, folder, msg_id, sender_email, display_name, subject, date_iso, timestamp, size_bytes, search_fold)`
- `sync_state` — resume cursor (`next_page_token` / oldest UID / newest UID), indexed count, estimate, last sync, complete flag, UIDVALIDITY

On connect, the GUI paints cached distinct senders immediately, then the user can Refresh, Load More, or Pre-load. Deletes remove the matching `msg_id` rows so counts and MB totals drop at once.

Sender totals are built with one newest-first scan of the current folder and reused until the cache changes. Opening an older cache adds `idx_messages_sender_timestamp` on `(account_key, folder, sender_email, timestamp DESC)`, a precomputed `search_fold` column, and keeps every stored header. Quoted local parts such as `"alice.bob"@example.com` are rewritten to `alice.bob@example.com` on upgrade. Cached message ids are kept in memory after the first load so each later page does not reread the whole folder. Quick Filter asks SQLite for matching `search_fold` text instead of building every header in Python. During Pre-load, chunk saves still update progress immediately, but full pane rebuilds are coalesced, wait for at least twice the last rebuild time, and do the cache scan off the Tk thread. Each rebuild is tagged with a generation so a late result cannot restore an old sender selection. The finished state is always painted when the load ends. Quick Filter, sender selection, and the final refresh run off the Tk thread. Selecting a sender reloads only the message pane and status. Cache reads use a second SQLite connection so they do not block preload writes.

Until the folder index is complete, Refresh keeps loading the next older window. After the index is complete, Refresh loads new mail oldest-first and advances `newest_uid` only through the contiguous UIDs that were actually fetched.

`--preload` uses the same cache and checkpoints on Ctrl+C.

## Threading model

- Tk runs on the main thread only.
- Connect, page fetch, pre-load, body download, search, and delete run on daemon worker threads.
- Workers push `progress` / `done` / `error` / `refresh` tuples onto a queue.
- `SpamCleanerApp._poll_queue` drains that queue with `root.after` and updates widgets. Many `refresh` events from one poll are collapsed into one background view refresh. Progress payloads also move a `ttk.Progressbar` on the Tk thread. Pre-load Index uses indexed headers versus the folder total when that total is known; otherwise the bar is indeterminate. The bar hides when work finishes, fails, or is cancelled.
- A `threading.Event` implements Stop / Cancel.
- The SQLite cache uses `check_same_thread=False` plus a re-entrant lock.

## Safety guards

- Password fields are masked. Passwords and tokens are never logged.
- `credentials.json`, `token.json`, `token-imap.json`, and `*.sqlite` are gitignored.
- Deletion always asks for confirmation with sender list, exact count, total MB, and Trash vs permanent.
- Permanent delete is labeled irreversible.
- Demo Mode lets the user rehearse the flow with no mailbox access.
- Header parsing uses `email.utils.parseaddr` and `email.header.decode_header`; malformed headers do not crash the UI.
- Addresses are lowercased so mixed-case aliases group together. Quoted local parts group with the unquoted form.
- Raw header bytes are decoded as UTF-8, with Latin-1 as the fallback. Addresses containing U+FFFD are treated as unknown and are never deleted as a group.
- UIDVALIDITY is stored per folder. Deletes pass the expected value and re-check it every time the source folder is selected, including after a reconnect. Gmail permanent delete checks Trash with Trash's own UIDVALIDITY.
- A missing Trash folder is not guessed. The delete stops and asks for the Trash folder name.
