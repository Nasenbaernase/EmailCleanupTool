# Build log

This log records how Email Cleanup Tool was built so the project can be walked through afterward.

## Goal

A local Python desktop GUI (`tkinter` / `ttk`) that groups Spam or Inbox by sender on Gmail or any IMAP host and bulk-deletes selected senders. Deliverable: source, tests, docs, and a git-tracked `.zip`. Not a web app.

Later requirements added:

- First-class Gmail API OAuth plus a beginner Cloud Console guide
- Classic three-pane Outlook/Thunderbird layout
- Large-mailbox paging, lazy bodies, server-side sender delete
- SQLite header cache and CLI pre-loader
- Per-sender and per-message sizes (`size_bytes`, UI in MB)
- Offline unit tests and inline documentation
- Windows PyInstaller spec and one-step `.exe` build script

## Environment

- OS: Linux
- Python: 3.12.3
- Tk: 8.6.14 (`python3-tk`)
- pytest: 7.4.4

Commands used to prepare the machine:

```bash
sudo apt-get update
sudo apt-get install -y python3-tk python3-pytest python3-venv
python3 -c "import tkinter; print(tkinter.TkVersion)"
```

## Repository

A new Origin draft repository was created for this project and cloned locally. Work was done on branch `cursor/gmail-spam-cleaner-e0c9`.

## Design decisions

1. **Stdlib GUI and IMAP.** `tkinter`, `imaplib`, `email`, and `sqlite3` keep Demo and IMAP usable with no pip install. Gmail API packages stay optional.
2. **`SpamBackend` interface.** One GUI talks to Demo, IMAP, and Gmail API.
3. **Header-only paging.** Listing never downloads full bodies. Page size defaults to 500.
4. **SQLite cache.** Cached senders appear immediately on the next launch. Resume cursors support Load More and overnight `--preload`.
5. **Server-side sender search.** Wiping a spammer from a huge Inbox does not require indexing every header first.
6. **Exact bytes, MB in the UI.** `sizeEstimate` / `RFC822.SIZE` / demo sizes are stored as integers. Sender totals, status bar, and delete confirmation use MB.
7. **Trash by default.** Permanent delete is labeled irreversible and, for OAuth, upgrades to `https://mail.google.com/`.
8. **OAuth Browse button.** The connect dialog lets the user pick `credentials.json` instead of typing a path.
9. **Secrets stay local.** Passwords are masked. `credentials.json`, `token.json`, and SQLite files are gitignored.

## Files created

### Package

- `email_cleanup_tool/__init__.py`, `__main__.py`, `cli.py`
- `models.py`, `headers.py`, `grouping.py`, `queries.py`, `paths.py`
- `cache.py`, `controller.py`
- `backends/base.py`, `demo.py`, `imap.py`, `imap_gmail.py`, `gmail_api.py`
- `ui/app.py`, `dialogs.py`, `styles.py`

### Launchers and packaging

- `run.py`, `run.bat`, `run_windows.bat`, `run.sh`, `run.command`, `Email Cleanup Tool.pyw`
- `packaging/email_cleanup_tool.spec` — windowed `EmailCleanupTool.exe`
- `scripts/build_windows_exe.bat` — venv, OAuth packages, PyInstaller
- `pyproject.toml`, `requirements.txt`, `requirements-dev.txt`, `requirements-oauth.txt`
- `.gitignore`

### Tests

- `tests/test_headers.py` — MIME decode, normalization, MB/KB formatting
- `tests/test_grouping.py` — counts, byte totals, sort, filter
- `tests/test_cache.py` — schema, upsert, aggregation, cursor resume, delete cleanup
- `tests/test_queries.py` — Gmail `q=` / label scope, Trash vs permanent bodies, IMAP `FROM`, 1,000-ID chunks
- `tests/test_demo_backend.py` — demo listing, paging, lazy body, delete
- `tests/test_imap_backend.py` — mocked `IMAP4_SSL`
- `tests/test_generic_imap.py` — custom hosts, STARTTLS, folder discovery, MOVE vs COPY
- `tests/test_gmail_api_backend.py` — mocked Gmail API, missing OAuth packages
- `tests/test_controller.py` — cache-first paging, folder switch, deletion
- `tests/test_gui_layout.py` — three-pane widgets, columns, toolbar, confirm dialog
- `tests/test_cli.py` — `--preload` demo run
- `tests/fakes.py` — offline IMAP and Gmail API fakes

### Docs

- `README.md`
- `docs/GMAIL_OAUTH_SETUP.md`
- `docs/ARCHITECTURE.md`
- `docs/BUILD_LOG.md`

## Implementation notes

- Demo Spam dataset: 38 messages, 10 senders, mixed-case addresses, multiple display names, sizes from about 8 KB to 820 KB. A smaller Inbox dataset includes both spammy and ordinary senders.
- IMAP folder discovery uses LIST flags (`\Spam`, `\Trash`, `\Inbox`) with `[Gmail]/Spam` fallbacks.
- Gmail metadata fetch uses `format="metadata"` and `metadataHeaders=["From","Subject","Date"]`, reading `sizeEstimate` from the same response.
- GUI workers marshal progress back to Tk through a queue. Delete confirmation is shown on the UI thread.

## Windows packaging

The user asked for a local Windows `.exe` build. Added:

- `packaging/email_cleanup_tool.spec` targets a windowed (`console=False`) one-file `EmailCleanupTool.exe`. Hidden imports cover `tkinter` and, when installed, `googleapiclient` / `google_auth_oauthlib` so OAuth works in the bundled exe.
- `scripts/build_windows_exe.bat` creates `.venv-build`, installs `requirements-oauth.txt` and `pyinstaller`, then runs `pyinstaller --clean --noconfirm packaging\email_cleanup_tool.spec` and prints `dist\EmailCleanupTool.exe`.
- `run_windows.bat` starts the app with Python when an `.exe` is not needed.

The `.exe` itself is built on the user's Windows machine; this Linux environment did not produce a Windows binary.

## Test results

```bash
python3 -m pytest -q
```

Result: **44 passed**.

GUI smoke check (Tk available on this machine):

```bash
python3 - <<'PY'
from email_cleanup_tool.ui.app import instantiate_for_smoke
from email_cleanup_tool.backends.demo import DemoBackend
root, app = instantiate_for_smoke(withdraw=True)
app.controller.connect(DemoBackend())
app.controller.preload_until_complete()
app.refresh_views()
print(len(app.sender_tree.get_children()), app.status_var.get())
root.destroy()
PY
```

Demo preload indexed 38 Spam messages, 10 senders, about 3.49 MB.

Live Gmail OAuth and live IMAP were not exercised here; those paths are covered with mocks. The live browser handshake is the only deferred end-to-end step.

## Header count box and Refresh loading (2026-12-25)

The user asked to speed up initial testing: choose how many headers to download, then click Refresh.

### Changes

- Replaced the page-size dropdown with `Headers: [ 1000 ] [ OK ]`.
- Changed `DEFAULT_PAGE_SIZE` from 500 to **1000**. CLI `--page-size` default matches.
- **OK** / Enter validates a positive integer, sets `controller.page_size`, and writes `Header limit set to N. Click Refresh to load.` It does **not** start a download.
- **Refresh** loads up to the configured header count when connected.
- Fixed `GmailApiBackend.fetch_page`: it previously did `page_size = max(1, min(int(page_size), 500))`, which clamped 1000 down to 500 *before* the multi-page `messages.list` loop. The method now keeps the requested count and still uses `maxResults=min(remaining, 500)` on each list call.
- Confirmed `DemoBackend` and `ImapGmailBackend` already honor arbitrary positive counts such as 1000.

### Commands and results

```bash
python3 -m pytest -q
```

Result: **51 passed**. New tests cover the default header count of 1000, the Headers Entry + OK button, OK without a backend fetch, invalid counts, Refresh loading with the configured count, Gmail API paging across multiple `messages.list` calls for `page_size=1000`, and Demo/IMAP honoring 1000.

## Generic IMAP support and rename to Email Cleanup Tool (2026-12-25)

The user asked the app to work with any IMAP host, then to rename the project so the branding is no longer Gmail-only.

### Generic IMAP

- Added `ImapBackend` with configurable host, port, `ssl` / `starttls`, username, and password.
- Kept `ImapGmailBackend` as a backwards-compatible subclass.
- `account_key()` is now `imap:<host>:<username_lower>`.
- Folder discovery uses RFC 6154 `\Junk` / `\Trash`, then provider fallbacks, plus optional Spam/Trash overrides.
- Move to Trash uses `UID MOVE` when `CAPABILITY` advertises `MOVE`; otherwise `COPY` + `\Deleted` + `EXPUNGE`.
- Permanent delete uses the Gmail Trash-then-expunge path on Gmail, and standard `\Deleted` + `EXPUNGE` on other servers.
- Connection Dialog mode is **IMAP (Any Email Host)** with provider presets and editable host/port/security/folder fields.
- CLI `--preload --backend imap` accepts `--host`, `--port`, and `--security`.

### Rename

- Package `gmail_spam_cleaner` → `email_cleanup_tool`
- Project / CLI name `email-cleanup-tool`
- Window title **Email Cleanup Tool**
- Data dir `email-cleanup-tool`, env vars `EMAIL_CLEANUP_TOOL_HOME` and `EMAIL_CLEANUP_TOOL_CACHE`
- PyInstaller spec `packaging/email_cleanup_tool.spec` builds `dist\EmailCleanupTool.exe`
- Deliverable zip `/opt/cursor/artifacts/email-cleanup-tool.zip`

### Commands and results

```bash
python3 -m pytest -q
```

Result: **58 passed**. New tests cover custom IMAP hosts, SSL/TLS and STARTTLS, RFC 6154 folder discovery, UID MOVE versus COPY+EXPUNGE, Gmail versus standard permanent delete, cache key isolation, IMAP dialog presets, and CLI `--host` / `--port` / `--security`.

## Default folder changed to Inbox (2026-12-25)

The user asked the app to open on **Inbox** instead of Spam.

- `SpamCleanerController.folder` now defaults to `FolderId.INBOX`.
- The GUI toolbar and Connection Dialog start on **Inbox**. Spam stays in the folder dropdown.
- CLI `--preload` defaults to `--folder INBOX`. `--folder SPAM` still works.
- Tests that exercise the Spam dataset now select Spam explicitly. New tests assert the Inbox default in the controller, GUI, Connection Dialog, and CLI parser.

```bash
python3 -m pytest -q
```

Result: **60 passed**. New tests assert `FolderId.INBOX` as the controller, GUI, Connection Dialog, and CLI `--preload` default. Spam remains selectable.

## Deliverable zip

After commit:

```bash
git archive --format=zip --prefix=email-cleanup-tool/ -o /opt/cursor/artifacts/email-cleanup-tool.zip HEAD
```

The archive contains git-tracked files only. SQLite caches, `credentials.json`, and `token.json` are excluded.

## Architecture diagram added (2026-12-28)

The owner asked to add the architecture diagram to the repository so the design can be reviewed visually on GitHub.

- Stored the PNG unchanged at `docs/email-cleanup-tool-architecture.png`.
- Embedded it in `docs/ARCHITECTURE.md` with a relative Markdown image link. The rest of that document is unchanged.
- Application code was not modified.

The diagram shows the Tkinter GUI, controller, SQLite header cache, and pluggable Demo / IMAP / Gmail API backends.

## Gmail IMAP Google sign-in replaces the Gmail API (2026-12-28)

The owner asked to stop using the Gmail REST API. Fast bulk loading is a must-have for mailboxes around 500,000 messages, and the REST quota (6,000 units per minute per user, 20 units per metadata `messages.get`) cannot keep up. Outlook and Thunderbird talk to Gmail over IMAP. This change does the same: `imap.gmail.com` with Google OAuth 2.0 and SASL XOAUTH2.

### Why the Gmail API was replaced

- Header loading over REST hit `403 rateLimitExceeded` / “Quota exceeded … Units per minute per user”.
- Pacing REST requests would make a 500,000-message index take many hours.
- IMAP can fetch thousands of header-only records without that per-minute REST budget.
- The owner asked to remove the Gmail API connection entirely, including the 250 default and the REST time-estimate warning.

### What changed

- Added `GmailImapOAuthBackend`: Desktop `credentials.json`, scope `https://mail.google.com/` plus OpenID email, token file `token-imap.json`.
- A leftover `token.json` that only has `gmail.modify` is ignored; the app asks the user to sign in again instead of failing.
- The Gmail address for XOAUTH2 comes from the ID token or OpenID userinfo, not from the Gmail API.
- Connect dialog mode **Gmail (Google sign-in)** is the recommended Gmail path. Demo and password IMAP stay available.
- Default header count stays **1000**.
- IMAP loading: first page uses sequence `FETCH` of the newest N messages (no `UID SEARCH ALL`); later pages use a UID window; header chunks are 400; consecutive UIDs collapse to ranges; `BODY.PEEK` so mail is not marked read.
- Dropped IMAP connections reconnect. OAuth access tokens refresh, including after Gmail’s ~1 hour IMAP OAuth session.
- Headers save to SQLite as each chunk arrives. Resume skips cached UIDs, does not skip unfetched messages, and does not mark the folder complete early.
- Permanent delete on this connection needs no second consent; both confirmation dialogs stay, and Move to Trash stays the default.
- Removed `backends/gmail_api.py`, Gmail REST helpers, Gmail API tests, and `google-api-python-client` from the OAuth extras.
- Docs now describe only IMAP + Google sign-in, including the Test users link [https://console.developers.google.com/auth/audience](https://console.developers.google.com/auth/audience), the consent text about sending mail (the app never sends), and the Gmail **Folder size limits** setting. `docs/ARCHITECTURE.md` notes that the embedded PNG still shows Gmail API.

Gmail API enablement: the IMAP protocol does not call REST. Cloud Console often hides Gmail scopes until the Gmail API is enabled, so the setup guide says to enable it only if `https://mail.google.com/` is missing from Data Access.

Old `gmail-api:` cache rows are left in SQLite. They use a different account key and REST message ids, so they are not mixed into IMAP UID deletes.

### Files touched

- `email_cleanup_tool/oauth.py`, `paths.py`, `cli.py`, `controller.py`, `queries.py`, `models.py`
- `email_cleanup_tool/backends/gmail_imap.py`, `imap.py`, `demo.py`, `base.py`, `__init__.py`
- `email_cleanup_tool/ui/app.py`, `dialogs.py`
- `tests/fakes.py`, `test_oauth.py`, `test_gmail_imap_oauth.py`, `test_imap_loading.py`, `test_imap_backend.py`, `test_header_limit.py`, `test_queries.py`, `test_packaging.py`
- `requirements-oauth.txt`, `requirements.txt`, `pyproject.toml`, `packaging/email_cleanup_tool.spec`, `scripts/build_windows_exe.bat`, `.gitignore`
- `README.md`, `docs/GMAIL_OAUTH_SETUP.md`, `docs/ARCHITECTURE.md`, `docs/BUILD_LOG.md`
- Removed `email_cleanup_tool/backends/gmail_api.py` and `tests/test_gmail_api_backend.py`

### Commands and results

```bash
python3 -m pytest -q
```

Result: **68 passed**. Tests are offline: mocked IMAP, mocked XOAUTH2, Demo data. Live Google sign-in was not exercised here.

## Follow-ups on Gmail IMAP sign-in (2026-12-28)

The owner asked for a few corrections before handing PR #3 over.

### IMAP always on

Personal Gmail accounts have had IMAP always on since January 2025 ([Gmail Help](https://support.google.com/mail/answer/7126229)). Docs and the Google sign-in error no longer tell the user to enable IMAP. Workspace accounts may still have IMAP controlled by an admin. The **Folder size limits** check stays.

### Diagnosable connect errors

`GmailImapOAuthBackend.connect` now includes a short cause. Tokens are stripped from that text.

### Expired Testing refresh tokens

If `creds.refresh` fails with `invalid_grant` or another refresh error, `load_or_authorize` opens a fresh browser sign-in instead of crashing.

### Near-expiry reconnect loop

Verified: `access_token_needs_refresh` is true within 120 seconds of expiry, `_ensure_session` dropped `_imap` without closing it, and `refresh_credentials` returned early while `creds.valid` was still true. That could reconnect on every command and leak the old socket. Near-expiry now refreshes, closes the old connection, and reconnects once.

### Delete reconnect and UID cache

Refresh for new mail and sender search already used live `UID SEARCH`, not `_uid_cache`. Load More did use the cache, and the cache was not cleared after delete or reconnect, so a later Load More could see stale UIDs. The cache is now cleared on reconnect and after each delete batch. Delete MOVE/COPY/STORE re-select the intended folder after a reconnect. Permanent delete no longer falls back to the newest Trash UIDs if the moved messages cannot be found.

### Commands and results

```bash
python3 -m pytest -q
```

Result: **74 passed**. New tests cover revoked refresh-token fallback, near-expiry refresh, connect-error sanitizing, UID-cache invalidation, and delete reconnect folder selection.

## Fast sender-list refresh for large mailboxes (2026-12-28)

PR #3 (`cursor/gmail-imap-oauth-22c1`) made bulk IMAP loading possible, and it also refreshes the window every time a 400-header chunk is saved. That refresh rebuilds the sender list. On a large Inbox the rebuild was the slow part, so this follow-up is a separate branch based on PR #3. PR #3 itself was left unchanged.

### What was slow

`HeaderCache.list_senders()` first grouped messages by sender, then ran two more queries **for every sender**:

1. all display names for that address, newest first
2. the latest `date_iso` for that address

`EXPLAIN QUERY PLAN` showed SQLite answering those per-sender queries with `idx_messages_timestamp`, which walks the whole folder. Cost grew with senders × messages:

| Synthetic mailbox | Before: `list_senders()` | After: one folder scan |
| --- | --- | --- |
| 1,000 messages, 100 senders | 0.020 s | 0.002 s |
| 10,000 messages, 1,000 senders | 1.756 s | 0.019 s |
| 20,000 messages, 20,000 senders | 134.372 s | 0.099 s |

The GUI refresh paid that cost again on every chunk. Before the fix, `refresh_views()` took 2.397 s for 10,000 messages / 1,000 senders, 10.382 s for 20,000 / 2,000, and 66.276 s for 50,000 / 5,000.

An extra index on `(account_key, folder, sender_email, timestamp DESC)` would have made the old per-sender queries cheaper, but a 500,000-message folder with thousands of senders would still run thousands of queries. The durable fix is to stop doing that.

### What changed

- `list_senders()` now reads the folder once, newest timestamp first, and aggregates count, size, latest date, and distinct display names in Python. Newest non-empty name is still the label; older distinct names stay searchable; an empty newest name still falls back to an older name.
- Opening a cache creates `idx_messages_sender_timestamp` if it is missing. Existing rows stay in place. That index also helps “messages from this sender, newest first”.
- The message pane still shows at most 2,000 rows. With an empty Quick Filter, SQLite now returns that window instead of loading every header in the folder.
- Subject text is loaded only when Quick Filter is non-empty.
- Chunk saves still post progress immediately. `_poll_queue` collapses many `refresh` events into one rebuild, waits about 0.4 s between rebuilds while a load is running, and always paints the final state when the load finishes.

Deletion safety is unchanged: Move to Trash remains the default, both confirmation dialogs remain, and deletes still remove the matching cached IDs.

### Commands and results

```bash
python3 -m pytest --override-ini addopts= -q
```

Result: **82 passed**. New tests cover newest-name aggregation, automatic index upgrade without data loss, sender-list time on 8,000 distinct senders, coalesced refreshes, throttling that still paints the finished state, Quick Filter, and selecting one sender.

After-fix timings on synthetic data, including a 500,000-message Inbox with 5,000 senders:

| Step | 50,000 messages / 5,000 senders | 500,000 messages / 5,000 senders |
| --- | --- | --- |
| Save one 400-header chunk on the already-filled cache | 0.006 s | 0.042 s |
| Build sender list (`list_senders`) | 0.094 s | 0.837 s |
| Search sender list (`sender00042`) | 0.164 s | 1.557 s |
| Sort sender list by size | 0.092 s | 0.840 s |
| Select one sender (cache query) | 0.000 s | 0.001 s |
| Full `refresh_views()` | 0.219 s | 1.389 s |
| Select that sender in the UI | 0.025 s | 0.257 s |

Search is slower than a plain rebuild because Quick Filter also scans subjects. At 500,000 messages the full window rebuild is about 1.4 seconds, mostly the sender-list scan plus drawing 5,000 Treeview rows. That is slower than a small mailbox, and still usable; the old per-sender scan would not have finished a refresh at this size in any practical time.

This work stays on `cursor/sender-list-refresh-perf-38c5` and is proposed as its own pull request on top of PR #3. It should land after PR #3, or be rebased onto `main` if PR #3 is merged first.

## 500,000-message preload, search, and IMAP paging (2026-12-28)

The owner asked for another pass before independent QA. The sender-list scan was already fast, but several other costs still grew with mailbox size.

### What was still slow

- Incremental refresh waited 0.4 s even when `refresh_views()` itself took about 1.4 s, and the timer started before the rebuild. During preload the Tk thread could stay busy almost continuously.
- Quick Filter rebuilt sender groups on every keystroke. With no sender selected, a query loaded every header in the folder into Python.
- After the first page, IMAP ran `UID SEARCH UID 1:<oldest-1>`, which returns every remaining UID. The `_uid_cache` key changed every page, so it never hit. A few hundred thousand UIDs can also exceed imaplib’s default 1,000,000-byte response line.
- `load_page` called `known_ids()` for the whole folder on every page. At 500,000 messages that reread took about 0.41 s per page.
- The first page fetched all N headers in one sequence `FETCH`.
- Status summary used `COUNT(DISTINCT sender_email)` on every refresh. Sender-wide delete searched IMAP again for every 500-id slice of the same sender.

### What changed

- Refresh interval is `max(0.4 s, 2 × last rebuild time)`, measured after the rebuild finishes. While a load is running, the cache scan for an incremental refresh runs on a background thread; Tk only paints the result. Progress text still updates immediately, and the finished state is still painted at the end.
- Sender groups are reused until the cache generation changes. Typing is debounced by 200 ms. Matching senders and messages are selected in SQLite with `LIKE`, then limited to the 2,000-row message window.
- Later IMAP pages search a bounded UID window and widen it only when UIDs are sparse. The first page fetches sequence headers in chunks of 400 and saves each chunk as it arrives. imaplib’s line limit is raised as a safety net for a large sender wipe.
- The cache keeps the known-id set in memory and updates it on insert and delete.
- Status sender counts reuse the cached sender groups. `UID SEARCH FROM` results are reused while resolving all ids for one sender.

Move to Trash remains the default, both confirmation dialogs remain, and generic IMAP uses the same paging path as Gmail Google sign-in.

### Commands and results

```bash
python3 -m pytest --override-ini addopts= -q
```

Result: **89 passed**. New tests cover bounded later-page searches, sparse UIDs, chunked first-page `FETCH`, reused known ids, reused sender groups, SQL Quick Filter, debounced typing, and a refresh interval that grows with the last rebuild.

A fake IMAP Inbox with 500,000 messages and 5,000 senders was preloaded through `ImapBackend` and `SpamCleanerController.preload_until_complete()`:

| Step | Result |
| --- | --- |
| Full preload | 500,000 indexed in 80.162 s, folder marked complete |
| Later-page `UID SEARCH` commands | 499 |
| Largest SEARCH reply | 1,000 UIDs, 6,999 bytes |
| Header `FETCH` commands | 1,500 (400-header chunks) |
| `known_ids` after preload | 0.000006 s |

Interaction timings on that 500,000-message cache:

| Step | Time |
| --- | --- |
| Full `refresh_views()` | 0.543 s |
| Quick Filter refresh (`sender00042`, no sender selected) | 1.336 s |
| Matching sender query | 0.463 s |
| Matching message query | 0.451 s |
| Select one sender | 0.202 s |
| Resolve loaded delete ids for that sender | 0.000 s |
| Save one 400-header chunk | 0.003 s |

The Quick Filter still scans subject text in SQLite, so it is slower than an unfiltered refresh. It no longer builds 500,000 Python message objects. Painting 5,000 sender rows remains part of the unfiltered refresh cost.

PR #3 was not modified. This follow-up stays on PR #4.

## Correctness fixes for background refresh, new mail, and Quick Filter (2026-12-28)

The paging work scaled, but the background refresh and new-mail paths had correctness bugs. These fixes stay on PR #4. The Headers count box and OK button still never start a download; loading from the mailbox still happens when Refresh is clicked.

### What was wrong

- A background `views` result could arrive after a newer refresh, search, sort, folder change, or selection change, then paint stale rows and restore the old sender selection. Delete acts on the selected senders, so that was unsafe.
- A synchronous paint cleared `_view_refresh_running` while a background job was still running, so two rebuilds could overlap.
- The background thread wrote `controller.query` and sort fields, racing with the UI.
- If Quick Filter hid the selected sender, the tree fell back to All Senders while messages and status still described the hidden sender.
- Painting always marked another refresh pending while a load was busy, even when no new headers had been saved. Restoring the tree selection also fired `<<TreeviewSelect>>` and re-queried messages on the Tk thread.
- Quick Filter still ran on the Tk thread, about 1.3 s at 500,000 messages. A long cache read also held the same lock preload uses for writes.
- If `_highest_uid` failed during Refresh, the code treated the mailbox as having no new mail. An empty new-mail result then fell through and reloaded the newest page.
- SQLite `LOWER()` only folds ASCII, so a Unicode query such as `ärger` could miss `Ärger`.

### What changed

- Every view computation carries a generation. Outdated results are discarded. Painting keeps the selection the user has at paint time, and messages/status follow that visible selection.
- Only the finished background job clears the running flag. A new pending refresh is started only when another refresh was requested.
- Background work reads an immutable snapshot and does not mutate controller query/sort fields.
- Quick Filter now runs in the background with the same stale-result protection.
- Cache reads use a second WAL connection, so a long sender-list scan does not hold the preload write lock.
- Quick Filter uses a Unicode `casefold` SQL function.
- New-mail lookup uses reconnect-safe `FETCH`, then `STATUS UIDNEXT`, then `UID SEARCH` for UIDs newer than the cursor. An empty new-mail or older-mail window stays empty and complete.

### Commands and results

```bash
python3 -m pytest --override-ini addopts= -q
```

Result: **97 passed**. New tests cover stale background results, the running-flag overlap, snapshot compute without mutating the controller, filtered-out sender fallback, pending-refresh bookkeeping, Unicode Quick Filter, empty new-mail refresh, and UIDNEXT fallback when the highest-UID fetch fails.

## Tk refresh coordination after real UI testing (2026-12-28)

The owner ran the real Tk window and found remaining refresh bugs. These fixes stay on PR #4.

### What was wrong

- Tk delivers `<<TreeviewSelect>>` after paint, when `_suppress_sender_select` is already false. The delayed event re-queried messages and bumped the view generation, which could invalidate the next background job.
- Selecting a sender while a background Quick Filter was running discarded the search. The sender list stayed unfiltered and `controller.query` became empty.
- After a background job finished, a pending load refresh restarted immediately and skipped the adaptive interval.
- If a search arrived while another background job was running and nothing was loading, the poll loop ran a synchronous `refresh_views()` on the Tk thread.
- Changing the message-column sort during an in-flight job could be overwritten by a pane computed with the old sort.
- `get_sync_state` used the long-read lock, so preload waited behind UI scans. Cache generation was also bumped before commit, so a reader could cache pre-commit rows under the new generation.

### What changed

- Painting remembers the selection it restored. A later selection event for that same selection is ignored.
- Selecting a sender no longer cancels an in-flight filter. The filter result is kept, and the message pane is recomputed for the current selection.
- A finished background job restarts an interactive search promptly, but load-driven refreshes stay on the adaptive throttle.
- Interactive searches stay on the background path even when the app is idle.
- A view result is applied only when query, sender sort, folder, and message-column sort still match the UI. Otherwise the refresh is rescheduled.
- Preload sync-state reads use the write connection again. Cache generation is bumped after commit. The sender-group cache stores its generation token and groups together, and it does not cache a scan if the generation changed while the scan ran.

### Commands and results

```bash
python3 -m pytest --override-ini addopts= -q
```

Result: **102 passed**.

A real Tk event-loop smoke test typed a Quick Filter, selected a sender while the background compute was running, and clicked around afterward. The filtered sender list and `controller.query` stayed in place.

## Independent QA fixes (2026-12-28)

Independent QA tested PR #4, which includes PR #3. The owner asked for every finding to be fixed before a retest. PR #3 was not modified.

### Findings and fixes

1. **Look-alike sender deletes.** IMAP `FROM` is a substring match. `search_sender_ids` now fetches From headers in chunks of 400 and keeps a UID only when the parsed address exactly equals the selected sender. Unparseable From headers are dropped. Search strings are quoted and escaped.
2. **UIDVALIDITY.** The live UIDVALIDITY is stored per account and folder. A change discards only that folder's local cache and resyncs. Deletes refuse to run unless the live UIDVALIDITY matches the stored one. An older cache with no stored value is kept only if a sample of cached UIDs still exists on the server; otherwise that folder cache is reset.
3. **New-mail gaps.** Refresh of new mail now takes the next contiguous UIDs after `newest_uid`, limited by the Headers count. Cancel advances `newest_uid` only through fetched mail. `newest_uid` stays the high-water mark while older pages load, and a regressed stored value is repaired from the highest cached UID.
4. **Expunge.** Deletes use `UID EXPUNGE` and check the response. Folder-wide `EXPUNGE` is not used. Without MOVE and UIDPLUS, the delete fails closed and tries to clear the `\\Deleted` flag.
5. **Refresh still loads older mail** until the folder is fully indexed. That behavior is unchanged and is documented in the README.
6. **Cancel on the first page** now keeps `oldest_uid` from the headers already fetched.
7. **Mail deleted elsewhere.** Refresh reconciles a bounded window of cached UIDs and removes a row only when a successful fetch shows the server no longer has it.
8. **Selected count.** The status bar shows the true selected message count and says when the pane is showing only the first 2,000.
9. **UI stalls.** Sender selection and the final refresh run off the Tk thread. A background refresh clears the pending load flag when it starts. Stale-result checks stay in place.
10. **OAuth tokens** are written atomically with mode 0600. A token with no recorded scopes is rejected, because it cannot prove IMAP access.
11. **Missing Trash.** The app no longer guesses the name `Trash`. Delete stops with a message asking the user to set the Trash folder.
12. **Addresses and sizes.** `"alice.bob"@example.com` groups with `alice.bob@example.com`. Sizes under 0.01 MB show KB instead of `0.00 MB`. The architecture diagram now shows Gmail IMAP OAuth.

### Commands and results

```bash
python3 -m pytest --override-ini addopts= -q
```

Result: **116 passed**.

500,000-message timings after these fixes:

| Step | Result |
| --- | --- |
| Sender list | 0.824 s |
| Quick Filter in the controller | 0.651 s |
| Selected sender count | 0.000 s |
| Fake IMAP preload of 500,000 headers | 122.968 s, folder complete |

The preload is slower than the earlier 80 s run because each page now checks UIDVALIDITY and the fake server does more bookkeeping. Sender-list and filter times stayed under one second.

## QA follow-up on incomplete fixes (2026-12-28)

A second review found that several QA fixes were incomplete. These changes stay on PR #4. PR #3 was not modified. Refresh still loads older mail until the folder is fully indexed.

### Findings and fixes

1. **New-mail gaps.** New mail is fetched oldest-first. `newest_uid` advances only through the contiguous fetched prefix. The old highest-UID repair now runs once as a cache migration, so an interrupted refresh cannot jump the high-water mark over a gap. If the highest UID cannot be read, the fallback takes the lowest new UIDs.
2. **Preload cost.** `max_cached_uid` is no longer scanned on every page.
3. **UIDVALIDITY on delete.** The expected value is passed into `delete_ids` and checked every time the source folder is selected, including after reconnects. A mismatch aborts the whole delete. Gmail Trash uses Trash's own UIDVALIDITY. Page load and exact-sender search also fail if UIDVALIDITY changes while they run.
4. **Legacy caches.** A cache with no stored UIDVALIDITY is kept only when a sample of cached sender, subject, date, and size still matches the server. A transient error leaves the cache in place and surfaces the error.
5. **COPY and search quoting.** MOVE or UIDPLUS is checked before COPY, so a server that cannot finish the move does not leave a duplicate in Trash. `imap_quote` rejects CR, LF, and other control characters. A cancelled exact-sender scan is not cached.
6. **Missing-mail reconcile.** Each refresh checks the next bounded UID range with `UID SEARCH`, then rotates. UIDVALIDITY is synced first. Cancellation, errors, and unreadable SEARCH replies prune nothing.
7. **Sender selection and counts.** Selecting a sender reloads only the message pane and status in the background. The selected count follows the Quick Filter, and All Senders also notes the 2,000-row cap. Quick Filter uses a precomputed `search_fold` column.
8. **Token write.** The token file is created with `tempfile.mkstemp` and mode 0600, then replaced atomically. A leftover `.tmp` from the older writer is removed. A real `google.oauth2.credentials.Credentials` loaded from `token-imap.json` reports its scopes, so a normal restart does not force another sign-in. A credentials object with no recorded scopes is still rejected.
9. **Quoted senders.** Existing cache rows with the old quoted local-part form are normalized on upgrade.
10. **Architecture diagram.** The diagram was redrawn in the original layered style, with readable labels, arrows between layers, and Gmail IMAP OAuth.
11. **Build log date.** This entry and the previous QA entry are dated 2026-12-28.

### Commands and results

```bash
python3 -m pytest --override-ini addopts= -q
```

Result: **136 passed**. The suite includes a real Tk event loop.

A real Tk smoke test typed a Quick Filter, selected a sender, and kept the filter in place.

500,000-message timings after this follow-up:

| Step | Result |
| --- | --- |
| Sender list | 0.865 s |
| Quick Filter in the controller | 0.258 s |
| GUI full refresh | 0.617 s |
| GUI Quick Filter | 1.247 s |
| GUI sender selection | 0.330 s |
| Selected sender count | 0.000 s |
| Fake IMAP preload of 500,000 headers | 105.747 s, folder complete |

Preload is faster than the 122.968 s run because pages no longer scan every cached id. It is still slower than the earlier 80 s run because each page checks UIDVALIDITY.

## QA retest follow-up (2026-12-28)

Independent QA retested `94c378a` and confirmed the original blockers were fixed. The remaining and new issues below were fixed on PR #4. PR #3 was not modified. Refresh still loads older mail until the folder is fully indexed.

### Findings and fixes

1. **Raw UTF-8 headers.** Header bytes are decoded as UTF-8, with Latin-1 as the fallback, so `josé@example.com` and `josá@example.com` stay distinct. MIME encoded-words still decode. An address containing U+FFFD is treated as untrustworthy. Cached rows that already contain U+FFFD are dropped on upgrade and the folder is marked incomplete so Refresh re-fetches them. Deletes refuse an ambiguous sender.
2. **Failed SEARCH.** `_uid_search` raises on NO, a missing reply, or a malformed reply. Page load then aborts without advancing cursors or marking the folder complete.
3. **OAuth scopes.** The scopes recorded in `token-imap.json` are checked before the token is loaded. google-auth is no longer given the requested scopes, because that replaces the saved ones. A refresh writes back the recorded scopes.
4. **Legacy cache sample.** The sample is spread across the full UID range. The cache is kept when surviving sampled headers match and missing messages are a small minority. Those missing rows can be reconciled later. The cache is reset only on a header mismatch or when too little can be verified.
5. **Tk stalls.** Load completion, folder changes, and message reloads no longer run `refresh_views()` on the Tk thread. A sender-only refresh no longer clears a pending full refresh.
6. **Reconcile coverage.** One Refresh walks the folder in bounded SEARCH windows of up to 20,000 UIDs, with an 8 second budget. A reconcile failure is reported in the progress line and does not fail the refresh. Errors still prune nothing.
7. **MOVE then COPY.** If MOVE returns NO, COPY runs only when UIDPLUS is present. Permanent delete also requires UIDPLUS before expunging.
8. **UIDVALIDITY reset.** If Refresh of new mail finds an empty cache after a reset, the load is treated as a fresh first page and keeps that page's cursor.
9. **Sender search cache.** Exact-sender UID results are reused only for one `resolve_delete_ids` call, so a later ALL search sees newly arrived mail.
10. **From parsing.** The first valid `local@domain` address is used. Text without a mailbox is `(unknown sender)`. Address structure is parsed before MIME display names are decoded, so an encoded display name cannot spoof the mailbox.
11. **Extra SELECT calls.** After a folder is already selected, UIDVALIDITY is rechecked with STATUS instead of another SELECT.

### Commands and results

```bash
python3 -m pytest --override-ini addopts= -q
```

Result: **151 passed**. The suite includes a real Tk event loop.

500,000-message timings after this retest follow-up:

| Step | Result |
| --- | --- |
| Sender list | 0.815 s |
| Quick Filter in the controller | 0.254 s |
| Fake IMAP preload of 500,000 headers | 102.461 s, folder complete, 501 SELECT commands |
| Real Tk GUI preload | 116.224 s, folder complete |
| Longest Tk poll during that GUI preload | 0.452 s |
| GUI Quick Filter | 2.538 s |
| GUI sender selection | 0.332 s |

The previous longest GUI preload stall was 7.0 s. Preload SELECT count fell because later validity checks use STATUS.

## Retest fixes before the next QA pass (2026-12-28)

These fixes stay on PR #4. PR #3 was not modified. Refresh still loads older mail until the folder is fully indexed.

### Findings and fixes

1. **Garbled-row cleanup.** Dropping U+FFFD rows is a one-time `user_version` migration and only removes untrustworthy sender addresses. A bad MIME subject such as `caf\ufffd` no longer resets folder progress on every launch.
2. **Reconcile cost.** Missing-mail checks use a sorted UID list and `bisect`, and the missing-id set is built once per window. Refresh reconciles only after the folder index is complete, with a 1 second budget.
3. **Folder switch.** Changing folder clears the sender and message panes immediately. Delete refuses to run until the displayed list belongs to the current folder and account.
4. **Selection mismatch.** A stale selection result clears the message pane and schedules a selection-only reload, not a full sender-tree rebuild.
5. **Quick Filter counts.** If the message pane is not capped, the selected count is the number of rows already loaded. That avoids a second full-folder count for the same query.
6. **Internationalized FROM search.** Non-ASCII sender searches use `UID SEARCH CHARSET UTF-8` with a literal. If the server cannot do that, the error tells the user to delete only the already loaded messages. Header parsing stops at the blank line that ends the headers.
7. **Gmail permanent delete.** UIDPLUS is checked before any move to Trash.
8. **Unknown senders.** Delete of `(unknown sender)` stays refused. The UI says so before the confirmation dialogs. Quoted local parts that contain spaces or commas are treated as unknown.

### Commands and results

```bash
python3 -m pytest --override-ini addopts= -q
```

Result: **157 passed**.

500,000-message GUI timings after these fixes:

| Step | Result |
| --- | --- |
| GUI `refresh_views()` | 0.626 s |
| GUI Quick Filter | 0.989 s |
| GUI background refresh | 0.977 s |

The previous GUI Quick Filter measurement was 2.538 s.

## Folder context and shared IMAP connection (2026-12-28)

QA retested `3f0deb1` and confirmed the previous findings were fixed. These new findings were fixed on PR #4. PR #3 was not modified. Refresh still loads older mail until the folder is fully indexed.

### Findings and fixes

1. **Folder switch during delete or load.** Each load, preload, delete resolution, delete, reconcile, and body fetch captures the backend, account, and folder when it starts. Resolved delete ids carry that folder, account, and UIDVALIDITY. The folder dropdown is disabled while busy, and a folder-change event during a busy operation is ignored.
2. **Shared IMAP connection.** Every public IMAP operation holds a reentrant lock for the whole call. `_uid_store_deleted` takes an explicit mailbox instead of `self._selected`. A preview waits on a worker thread and shows that it is waiting. Gmail permanent delete uses COPYUID from MOVE or COPY when the server provides it, instead of one X-GM-MSGID search per message.
3. **Legacy header compare.** Cached and server headers are compared with whitespace and unfolding ignored. Size and date are the immutable checks. A formatting-only subject difference does not reset the folder cache.
4. **Gmail permanent delete lookup failure.** If mail was moved to Trash but could not be expunged, the error says so, and those source rows are removed from the cache.
5. **From parsing.** `user@localhost`, `News@Site <news@site.com>`, and `Bob [ACME] <bob@x.com>` use the real mailbox. The bracketed addr-spec wins over an address-like display name.
6. **Per-header decoding.** Each header is decoded separately, so a Latin-1 Subject does not change a UTF-8 From.
7. **Stale senders.** A one-time migration rewrites invalid cached senders such as `not` to `(unknown sender)`.
8. **Display-name spoofing.** The bracketed address is chosen deterministically, so `bob@bank.com <evil@evil.com>` is `evil@evil.com` on every supported Python.
9. **Preview cache.** Preview bodies are keyed by account, folder, UIDVALIDITY, and UID. A late result from another folder is dropped.

### Commands and results

```bash
python3 -m pytest --override-ini addopts= -q
```

Result: **165 passed**.

500,000-message GUI timings:

| Step | Result |
| --- | --- |
| GUI `refresh_views()` | 0.622 s |
| GUI Quick Filter | 0.908 s |

## COPYUID and From-parser regressions (2026-12-28)

Review of `422301f` found regressions. These fixes stay on PR #4. PR #3 was not modified. Refresh still loads older mail until the folder is fully indexed.

### Findings and fixes

1. **COPYUID.** COPYUID parsing was removed. Gmail permanent delete reads X-GM-MSGID before the move, then finds the matching Trash UIDs in one bounded FETCH pass. An error after the move says the messages are in Trash.
2. **From parsing.** Quoted strings and comments are skipped. A display name or comment cannot choose the sender. Malformed headers become `(unknown sender)`. The display name comes from the same mailbox.
3. **Close.** Closing the window cancels work, destroys the window, and disconnects without waiting indefinitely on the IMAP lock.
4. **Locks.** Gmail Google sign-in `connect` takes the connection lock. Folder discovery does too.
5. **Preview.** The preview says `Loading message…` unless the connection is busy. A preview error replaces that text instead of leaving it on screen.
6. **Legacy compare.** If size and date match and the cached sender is garbled or otherwise not a usable mailbox, the cache is kept. Two different real senders still reset it.
7. **Captured backend.** Delete uses the backend stored when the ids were resolved.

### Commands and results

```bash
python3 -m pytest --override-ini addopts= -q
```

Result: **171 passed**.

500,000-message GUI timings:

| Step | Result |
| --- | --- |
| GUI `refresh_views()` | 0.635 s |
| GUI Quick Filter | 0.920 s |

## Preview busy check and bounded Trash lookup (2026-12-28)

Review of `33d1ecf` found a Python 3.10-3.13 crash and a Trash lookup that scanned the whole folder. These fixes stay on PR #4. PR #3 was not modified. Refresh still loads older mail until the folder is fully indexed.

### Findings and fixes

1. **Preview busy check.** `connection_busy` no longer calls `RLock.locked()`, which is missing on Python 3.10-3.13. It uses a connection user count instead. Clicking a message on a real IMAP backend no longer crashes.
2. **Trash lookup.** Permanent delete records Trash UIDNEXT before the move, then looks only at Trash UIDs at or above that value and matches exact X-GM-MSGID. Trash stays selected across FETCH chunks unless a reconnect happened. If some moved messages are not found, the result says some remain in Trash. Messages whose Gmail ids could not be read are not moved.
3. **Preview errors.** Error text is shown and is not stored in `_body_cache`.
4. **Shutdown flag.** `_closing` stops reconnects. A failed connect closes the socket without leaving the backend permanently disabled.
5. **Cache close.** Closing the window disconnects the backend and leaves the SQLite cache for WAL cleanup instead of closing it from a daemon thread while workers may still run.

### Commands and results

```bash
python3 -m pytest --override-ini addopts= -q
```

Python 3.12.3, where `RLock.locked()` is unavailable. Result: **176 passed**.

## Comma display names in From headers (2026-12-29)

The owner approved a small From-parser fix on PR #4. PR #3 was not modified.

### Finding and fix

`_mailboxes_from_header` treated a comma after plain text as a malformed address list, so `ACME, Inc. <news@acme.com>`, `Bob Smith, Jr. <bob@x.com>`, and `Doe, Bob <bob@x.com>` became `(unknown sender)`. A comma now stays in the display name when a real angle-bracketed mailbox follows in the same entry. The sender still comes only from that bracketed mailbox outside quotes and comments. A valid bare mailbox before a comma is still its own address. If no bracketed mailbox follows, the header stays unknown. The strict `getaddresses` cross-check still accepts these display names on Python versions that provide it.

### Commands and results

```bash
python3 -m pytest --override-ini addopts= -q
```

Result: **178 passed**.

## Graphical progress bar (2026-12-31)

The owner asked for a visible progress bar while headers load and while mail is deleted. Until now the window only printed progress in the status line, for example `Loaded 400 / 500000...` or `Deleted 7 / 20...`. A long Pre-load Index of a large folder was hard to follow from that text alone.

### What changed

A `ttk.Progressbar` now appears just above the status bar whenever Refresh, Load More, Pre-load Index, Connect, or Delete All from Sender(s) is running.

- **Pre-load Index** fills the bar from headers already indexed versus the folder total, when that total is known. If the folder size is not known yet, the bar uses indeterminate mode and moves back and forth.
- **Refresh** and **Load More** fill the bar from the current page counts already shown in the status line. IMAP reports the whole-folder size as the callback total even while one page is downloading, so the bar uses the `Loaded X / Y` page numbers instead of jumping to a tiny fraction of a 500,000-message folder.
- **Delete** fills the bar from `Deleted X / Y`.
- The bar hides and resets when the job finishes, fails, or is cancelled with Stop / Cancel.
- Worker threads still only put progress on the existing UI queue. The Tk thread paints the bar. Updates are coalesced and throttled so a 500,000-header preload does not flood the window.
- What gets loaded, fetched, or deleted did not change. Delete safety checks are unchanged.

### Files

- `email_cleanup_tool/ui/app.py` — progress bar widget, queue painting, hide/reset
- `email_cleanup_tool/ui/styles.py` — bar colors that match the status line
- `tests/test_progress_bar.py` — mapping, hide/reset, Demo preload and delete
- `tests/test_gui_layout.py` — toolbar smoke check now also looks for the bar
- `README.md` — toolbar / large-mailbox notes
- `docs/ARCHITECTURE.md` — one threading note

### Commands and results

```bash
sudo apt-get install -y python3-tk python3-pytest
python3 -m pytest --override-ini addopts= -q
xvfb-run -a python3 /tmp/progress-bar-check/check_demo_progress.py
```

Result: **189 passed**, 2 skipped (optional Google packages not installed). The xvfb Demo Mode check showed the bar appear, move from a few percent to 100% during Pre-load Index, move during delete, stay visible after Stop until the job ended, then hide.

## Sender search, keep checkboxes, delete size, last account (2027-01-01)

The owner asked for four wishlist items in one pull request. Each item is its own commit so it can be reviewed separately. The progress bar from the previous change still runs during loads, sender search, and deletes.

### What changed

1. **Find a sender before the folder is fully scanned.** Quick Filter only looks at headers already saved on this computer. A new **Find sender on server** box asks the mail server for that address or name (`SEARCH FROM`, and Gmail `X-GM-RAW from:` when the server supports it). Matching headers are downloaded in chunks and saved like a normal load. The folder’s place in the scan is not moved, so Load More cannot skip mail. Stop / Cancel still works.

2. **Keyword filter and Keep checkboxes.** In a sender’s message list you can type a keyword (subject is enough). Each row has a **Keep** box. **Select all** and **Deselect all** apply to the rows that currently match the keyword. Delete, including Delete ALL from sender, removes the other messages and never deletes a kept one. The confirmation shows how many messages are kept and how many will be deleted.

3. **Delete ALL size was too small.** The confirmation added up only messages already in the cache. Example: 779 cached emails = 31.84 MB, while ALL found 1972 messages and still showed 31.84 MB. The app now reads sizes for the missing messages (the same header download used to verify the sender) and saves those headers. If a size cannot be read, the dialog says so instead of showing a wrong total.

4. **Last account on reopen.** The app remembers the last connection type, host, port, username, folder, and credentials-file path next to the cache. Cached mail for that account appears immediately. Demo reconnects by itself. Gmail reconnects when the saved Google token is still usable. The IMAP password is not stored in that settings file. An optional `keyring` package can remember it in the operating system; otherwise the app asks. **Forget saved account** clears the saved details.

### Files

- `email_cleanup_tool/ui/app.py` — Search server, keyword, Keep boxes, last-account restore, Reconnect
- `email_cleanup_tool/ui/dialogs.py` — keep/delete counts, Forget saved account, pre-filled Connect
- `email_cleanup_tool/controller.py` — server sender search, keep-id delete guard, real size totals, offline cache view
- `email_cleanup_tool/cache.py` — keyword filter on the message list
- `email_cleanup_tool/backends/imap.py`, `demo.py`, `base.py` — server From search and header save during sender verify
- `email_cleanup_tool/queries.py` — Gmail `X-GM-RAW from:` helper
- `email_cleanup_tool/settings.py` — last-account file and optional keyring
- `email_cleanup_tool/oauth.py` — silent Gmail token check
- `tests/test_server_sender_search.py`, `tests/test_keep_and_keyword.py`, `tests/test_delete_all_sizes.py`, `tests/test_last_account.py`
- `README.md`, `docs/ARCHITECTURE.md`

### Commands and results

```bash
sudo apt-get update
sudo apt-get install -y python3-tk python3-pytest
python3 -m pytest --override-ini addopts= -q
xvfb-run -a python3 /tmp/wishlist-check/check_demo_wishlist.py
```

Result: **210 passed**, 2 skipped (optional Google packages not installed). The xvfb Demo Mode check loaded 5 lottery headers with Search server before a full scan, showed that sender in the list, filtered the message list with the keyword `unclaimed` from 5 rows to 1, toggled Keep with Select all / Deselect all, and confirmed the last-account file had no password. The progress bar widget was still present.
