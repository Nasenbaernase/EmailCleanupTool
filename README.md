# Email Cleanup Tool

A local Python desktop app that connects to Gmail or any IMAP email host, groups **Spam** or **Inbox** by sender, and bulk-deletes mail from one or more selected senders.

This is a **desktop GUI** (`tkinter` / `ttk`). It is meant to be downloaded as a `.zip` and run on your own computer. It is not a web app.

Three connection modes share the same window:

| Mode | What you need | Third-party packages |
| --- | --- | --- |
| **Demo Mode** | Nothing. Try every feature offline. | None |
| **IMAP (Any Email Host)** | IMAP host, username, and password / App Password | None |
| **Gmail API (OAuth 2.0)** | Desktop `credentials.json` from Google Cloud | `requirements-oauth.txt` |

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

On first launch choose **Demo Mode** and click **Connect**. You should see senders, message counts, and **Size (MB)** immediately.

---

## Using the mail-client window

The layout follows a classic three-pane mail reader:

1. **Toolbar** — Connect / Account, Refresh, Load More, Pre-load Index, Stop / Cancel, Delete All from Sender(s), Trash vs Permanent Delete, folder, **Headers: [ 1000 ] [ OK ]**, and Quick Filter.
2. **Left pane** — **All Senders**, then each unique sender with Count, **Size (MB)**, and Latest Date. Multi-select is supported. Default sort is highest email count; you can also sort by size, date, or name.
3. **Top-right pane** — messages for the selected sender(s): Subject, From, Date, Size.
4. **Bottom-right pane** — Subject, From, Date, Size, and a plain-text preview. The body is downloaded only when you click a message.
5. **Status bar** — backend, folder, indexed count, sender count, total **MB**, and selection summary.

Keyboard shortcuts: **F5** refresh, **Delete** bulk-delete, **Ctrl+F** focus the filter, **Esc** stop a running load.

### Large mailboxes (hundreds of thousands of messages)

The app never downloads an entire 500,000-message Inbox at once.

- Type a header count in **Headers** (default **1000**) and click **OK** or press Enter. The app validates that the value is a positive integer, stores it, and updates the status bar. **OK does not start a download.**
- Click **Refresh** to load up to that many headers. Gmail API requests stay capped at 500 IDs per `messages.list` call, so a count of 1000 or 2500 is filled across multiple pages.
- **Load More** continues from the saved cursor (Gmail `pageToken` or IMAP UID window, newest first).
- **Stop / Cancel** pauses loading; progress is kept in a local SQLite cache.
- **Pre-load Index** keeps paging in the background until the folder is fully indexed.
- When you connect again, cached senders appear immediately, then you can continue indexing.

To wipe a spammer you spotted in the newest page, choose **Find and delete ALL emails from the selected sender(s)** in the confirmation dialog. The app searches the server (`from:` / IMAP `FROM`) and deletes in batches, without downloading every header in the folder.

### Deletion safety

- Default action is **Move to Trash**.
- **Permanently Delete** is marked irreversible.
- A confirmation dialog always lists the selected senders, the exact message count, and the total **MB** that will be freed.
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
4. Confirm IMAP is enabled in Gmail settings.

The password field is masked. Passwords and tokens are never written to the log.

Move to Trash uses `UID MOVE` when the server advertises it, otherwise `COPY` + `\Deleted` + `EXPUNGE`. Permanent delete on Gmail moves mail to Trash and expunges it there; other IMAP servers expunge in the current folder.

---

## Gmail API (OAuth 2.0) — first-class path

OAuth is the official Google sign-in path. Follow the click-by-click guide:

**[docs/GMAIL_OAUTH_SETUP.md](docs/GMAIL_OAUTH_SETUP.md)**

Short version:

1. Install optional packages:

```bash
pip install -r requirements-oauth.txt
```

2. Create a Google Cloud project, enable the Gmail API, configure the OAuth consent screen (**External**, **Testing**), add your Gmail address as a **Test user**, and create a **Desktop app** OAuth client.
3. Download the JSON and keep it as `credentials.json` (do not commit it).
4. In the app choose **Gmail API (OAuth 2.0)**, click **Browse…**, select `credentials.json`, then **Connect**.
5. Sign in on the Google consent page in your browser. The app stores `token.json` next to the credentials file (also gitignored).

If the Google packages are missing, Demo Mode and IMAP still work. The OAuth mode shows install instructions instead of crashing.

Scopes:

- `https://www.googleapis.com/auth/gmail.modify` — list mail and **Move to Trash**.
- `https://mail.google.com/` — required for **permanent** delete that bypasses Trash.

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

# Gmail API
python -m email_cleanup_tool --preload --backend gmail-api --folder INBOX --credentials credentials.json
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

Tests are offline: Demo data, mocked IMAP, and a mocked Gmail API client. The live browser OAuth handshake is not required.

---

## Project layout

```
email_cleanup_tool/     Application package
  backends/             Demo, IMAP, Gmail API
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
