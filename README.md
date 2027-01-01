# Email Cleanup Tool

A local Python desktop app that connects to Gmail or any IMAP email host, groups **Spam** or **Inbox** by sender, and bulk-deletes mail from one or more selected senders.

This is a **desktop GUI** (`tkinter` / `ttk`). It is meant to be downloaded as a `.zip` and run on your own computer. It is not a web app.

Three connection modes share the same window:

| Mode | What you need | Third-party packages |
| --- | --- | --- |
| **Demo Mode** | Nothing. Try every feature offline. | None |
| **Gmail (Google sign-in)** | Desktop `credentials.json` from Google Cloud. Recommended for Gmail, including very large mailboxes. | `requirements-oauth.txt` |
| **IMAP (Any Email Host)** | IMAP host, username, and password / App Password | None |

Default folder is **Inbox**. You can switch to **Spam** in the folder dropdown, or pass `--folder SPAM` to the pre-loader.

---

## Quick start

Python **3.10+** with Tk support is required.

### Windows

1. Install Python from [python.org](https://www.python.org/downloads/). Check **Add python.exe to PATH** and leave **tcl/tk** enabled.
2. Unzip `email-cleanup-tool.zip`.
3. Double-click `run_windows.bat` (or `run.bat` / `Email Cleanup Tool.pyw`).
4. Or open Command Prompt in the unzipped folder:

```bat
python -m email_cleanup_tool
```

#### Build a standalone `EmailCleanupTool.exe` (optional)

You can run the app with Python, or build a native windowed executable on your Windows PC:

1. Unzip the project.
2. Double-click `scripts\build_windows_exe.bat`.
3. The script creates `.venv-build`, installs OAuth packages and PyInstaller, then runs:

```bat
pyinstaller --clean --noconfirm packaging\email_cleanup_tool.spec
```

4. When it finishes, start `dist\EmailCleanupTool.exe`.

The spec builds a windowed (`console=False`) one-file executable and bundles Tk plus the optional Google API libraries when they are installed in the build environment. Keep `credentials.json` available for OAuth Browse, the same as when running from Python.

### macOS

1. Install Python 3 from [python.org](https://www.python.org/downloads/) (the installer includes Tk).
2. Unzip the archive.
3. Double-click `run.command`, or in Terminal:

```bash
cd email-cleanup-tool
python3 -m email_cleanup_tool
```

If macOS blocks `run.command`, right-click it and choose **Open**.

### Linux

```bash
# Debian / Ubuntu
sudo apt-get install python3 python3-tk

cd email-cleanup-tool
python3 -m email_cleanup_tool
```

On first launch choose **Demo Mode** and click **Connect**. You should see senders, message counts, and **Size (MB)** immediately. Later launches restore the last account and its cached mail.

---

## Using the mail-client window

The layout follows a classic three-pane mail reader:

1. **Toolbar** — Connect / Account, Reconnect, Refresh, Load More, Pre-load Index, Stop / Cancel, Delete All from Sender(s), Trash vs Permanent Delete, folder, **Headers: [ 1000 ] [ OK ]**, and Quick Filter.
2. **Left pane** — **All Senders**, then each unique sender with Count, **Size (MB)**, and Latest Date. Multi-select is supported. Default sort is highest email count; you can also sort by size, date, or name.
3. **Top-right pane** — messages for the selected sender(s): Keep, Subject, From, Date, Size. A **Keyword** box filters that list. **Select all** / **Deselect all** check or uncheck Keep on the rows that currently match the keyword.
4. **Bottom-right pane** — Subject, From, Date, Size, and a plain-text preview. The body is downloaded only when you click a message.
5. **Progress bar** — a horizontal bar above the status line while headers load (Refresh, Load More, Pre-load Index) or mail is deleted. It fills as work advances, and it hides when the job finishes, fails, or is stopped.
6. **Status bar** — backend, folder, indexed count, sender count, total **MB**, and selection summary.

Keyboard shortcuts: **F5** refresh, **Delete** bulk-delete, **Ctrl+F** focus the filter, **Esc** stop a running load.

### Large mailboxes (hundreds of thousands of messages)

The app never downloads an entire 500,000-message Inbox at once.

- Type a header count in **Headers** (default **1000**) and click **OK** or press Enter. The app validates that the value is a positive integer, stores it, and updates the status bar. **OK does not start a download.**
- Click **Refresh** to load up to that many headers. The default is **1000**. Until the folder index is complete, Refresh keeps loading the next older window. After the index is complete, Refresh loads new mail oldest-first from the last high-water mark, so a cancel cannot skip lower UIDs.
- **Load More** continues from the saved cursor (IMAP UID window, newest first).
- **Stop / Cancel** pauses loading; headers already fetched stay in the local SQLite cache.
- **Pre-load Index** keeps paging in the background until the folder is fully indexed.
- When you connect again, cached senders appear immediately, then you can continue indexing.
- Opening an existing SQLite cache upgrades it automatically. Headers already stored are kept.
- While Pre-load Index is running, the status line still shows progress, the progress bar tracks indexed headers against the folder total when that total is known, and the sender list updates periodically instead of rebuilding after every 400-header chunk. If the folder size is not known yet, the bar moves back and forth until a total is available.
- Refresh, Load More, and Delete All from Sender(s) use the same bar. Delete progress follows the deleted count, for example 7 of 20.
- Later Load More / Pre-load pages ask IMAP for a small UID window, not every remaining message in the folder.
- Quick Filter waits briefly after typing, then searches the local cache.
- **Find sender on server** looks up a sender address or name on the mail server even if that sender is not in the cache yet. IMAP uses `SEARCH FROM`. Gmail can also use `X-GM-RAW from:`. Matching headers are saved like a normal load. The folder’s resume cursor is left unchanged, so Load More cannot skip mail. Stop / Cancel and the progress bar apply.
- In a sender’s message list, type a **Keyword** to filter by subject. Check **Keep** on messages you want to spare. **Select all** and **Deselect all** apply to the rows that currently match the keyword. Delete then removes that sender’s other messages, including mail found on the server that was not cached yet. Kept messages are never deleted.
- Gmail IMAP downloads headers and sizes only (`BODY.PEEK`), so messages are not marked read and bandwidth stays well below Gmail’s roughly 2,500 MB/day IMAP download limit for header indexing.

To wipe a spammer you spotted in the newest page, choose **Find and delete ALL emails from the selected sender(s)** in the confirmation dialog. IMAP `FROM` search is only a candidate list. The app fetches each candidate's From header and deletes a message only when the parsed address exactly matches the selected sender. The confirmation shows the real count and **MB**, including messages that were not cached yet. If a size cannot be read, the dialog says so instead of showing a wrong total.

When you start the app again, it restores the last connection type, host, port, username, folder, and credentials-file path, and shows cached mail for that account right away. **Reconnect** signs in again. Demo Mode reconnects automatically. Gmail Google sign-in reconnects automatically when a saved token is still valid. IMAP passwords are not stored in the settings file; install the optional `keyring` package to remember a password in the operating system store, otherwise the app asks for it. **Forget saved account** in Connect / Account clears the saved details.

### Deletion safety

- Default action is **Move to Trash**.
- **Permanently Delete** is marked irreversible.
- A confirmation dialog always lists the selected senders, the keep count, the exact delete count, and the total **MB** that will be freed.
- After deletion, the sender list, message list, and SQLite cache are updated, and a summary reports how many messages were removed.

---

## IMAP (Any Email Host)

IMAP works with the Python standard library only. Choose **IMAP (Any Email Host)** in the Connection Dialog.

1. Pick a **Provider preset** (`Gmail`, `Outlook / Microsoft 365`, `Yahoo Mail`, `iCloud Mail`, `Fastmail`) or **Custom IMAP**.
2. Confirm or edit **IMAP Host**, **Port**, and **Security** (`SSL/TLS` on port 993, or `STARTTLS` on port 143).
3. Enter the **Username / Email** and **Password / App Password**.
4. Leave Spam/Trash folder fields blank to auto-detect, or type a custom folder name if the server uses a non-standard mailbox.
5. Click **Connect**.

Folder detection uses RFC 6154 `SPECIAL-USE` flags (`\Junk`, `\Trash`) and common names such as `Spam`, `Junk E-mail`, `Bulk Mail`, `Deleted Items`, and `[Gmail]/Spam`.

**Gmail App Password** (when the preset is Gmail):

1. Turn on 2-Step Verification: [https://myaccount.google.com/security](https://myaccount.google.com/security).
2. Open App Passwords: [https://myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords).
3. Create an app password named `Email Cleanup Tool`.
4. Personal Gmail accounts have IMAP always on; there is nothing to enable. For a Google Workspace account, ask the admin if IMAP is allowed.

The password field is masked. Passwords and tokens are never written to the log.

Move to Trash uses `UID MOVE` when the server advertises it, otherwise `COPY` + `\Deleted` + `EXPUNGE`. Permanent delete on Gmail moves mail to Trash and expunges it there; other IMAP servers expunge in the current folder.

---

## Gmail (Google sign-in) — recommended Gmail path

This is the Outlook / Thunderbird style connection: IMAP to `imap.gmail.com` with Google OAuth 2.0 (SASL XOAUTH2). Follow the click-by-click guide:

**[docs/GMAIL_OAUTH_SETUP.md](docs/GMAIL_OAUTH_SETUP.md)**

Short version:

1. Install optional packages:

```bash
pip install -r requirements-oauth.txt
```

2. Create a Google Cloud project, configure the OAuth consent screen (**External**, **Testing**), create a **Desktop app** OAuth client, then add yourself as a Test user at [Google Auth Platform → Audience](https://console.developers.google.com/auth/audience).
3. Download the JSON and keep it as `credentials.json` (do not commit it).
4. Personal Gmail accounts have IMAP always on; there is nothing to enable. For a Google Workspace account, ask the admin if IMAP is allowed. In Gmail settings, set **Folder size limits** to **Do not limit the number of messages in an IMAP folder** so a 500,000-message Inbox is fully visible.
5. In the app choose **Gmail (Google sign-in)**, click **Browse…**, select `credentials.json`, then **Connect**.
6. Sign in on the Google consent page. Google asks to **Read, compose, send, and permanently delete all your email from Gmail**. This app never sends mail. The app stores `token-imap.json` next to the credentials file (gitignored). A leftover `token.json` from the old Gmail API mode is not reused; sign in again if asked.

If the Google packages are missing, Demo Mode and IMAP still work. Google sign-in shows install instructions instead of crashing.

The IMAP protocol itself does not call the Gmail REST API. If Cloud Console does not list the `https://mail.google.com/` scope, enable the Gmail API in that project so the scope can be added, then continue with IMAP.

---

## Optional overnight pre-loader (CLI)

Index a huge folder without leaving the GUI open:

```bash
# Demo
python -m email_cleanup_tool --preload --backend demo
python -m email_cleanup_tool --preload --backend demo --folder SPAM

# IMAP (password from the environment or a prompt; never pass it on a shared command line if you can avoid it)
set IMAP_PASSWORD=your-password
python -m email_cleanup_tool --preload --backend imap --folder INBOX --email you@example.com --host imap.example.com --port 993 --security ssl

# Gmail Google sign-in (IMAP + XOAUTH2)
python -m email_cleanup_tool --preload --backend gmail --folder INBOX --credentials credentials.json
```

Ctrl+C checkpoints the resume cursor. The next run continues from the last saved page.

Cache location (override with `--cache` or `EMAIL_CLEANUP_TOOL_CACHE`):

- Windows: `%LOCALAPPDATA%\email-cleanup-tool\headers.sqlite`
- macOS: `~/Library/Application Support/email-cleanup-tool/headers.sqlite`
- Linux: `~/.local/share/email-cleanup-tool/headers.sqlite`

The cache stores headers and exact `size_bytes` only. It is never committed to git or packed into the zip.

---

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

Tests are offline: Demo data, mocked IMAP, and mocked Google sign-in. The live browser OAuth handshake is not required.

---

## Project layout

```
email_cleanup_tool/     Application package
  backends/             Demo, IMAP, Gmail Google sign-in
  ui/                   Tkinter mail-client window
  cache.py              SQLite header cache
  controller.py         Paging, grouping, deletion
packaging/              PyInstaller spec for EmailCleanupTool.exe
scripts/                Windows EXE build script
docs/                   Architecture, OAuth setup, build log
tests/                  Offline unit tests
```

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the threading model, cache, and large-mailbox design.

<!-- GitHub push access verified on 2026-12-26 -->
