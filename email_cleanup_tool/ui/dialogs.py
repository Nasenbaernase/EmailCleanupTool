"""Connection, confirmation, and error dialogs."""

from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Optional

from ..backends.base import oauth_packages_available
from ..backends.imap import IMAP_PRESETS, normalize_security
from ..headers import format_size_mb
from ..models import DeleteMode, DeleteScope, FolderId

IMAP_MODE = "IMAP (Any Email Host)"
SECURITY_LABELS = {"ssl": "SSL/TLS", "starttls": "STARTTLS"}
SECURITY_VALUES = {"SSL/TLS": "ssl", "STARTTLS": "starttls"}


class ConnectionDialog(tk.Toplevel):
    """Collect Demo / IMAP / OAuth settings. Password characters stay masked."""

    def __init__(
        self,
        master: tk.Misc,
        initial_folder: FolderId = FolderId.INBOX,
        initial: Optional[dict] = None,
    ) -> None:
        super().__init__(master)
        self.title("Connect / Account")
        self.resizable(False, False)
        self.result: Optional[dict] = None
        self.forgot = False
        self.transient(master)
        self.grab_set()

        saved = initial or {}
        self._saved_host = bool(saved.get("host"))
        saved_mode = str(saved.get("mode") or "Demo Mode")
        saved_folder = str(saved.get("folder") or initial_folder.label)
        if saved_folder.upper() == "SPAM":
            saved_folder = "Spam"
        elif saved_folder.upper() == "INBOX":
            saved_folder = "Inbox"
        self.mode = tk.StringVar(value=saved_mode if saved_mode else "Demo Mode")
        self.folder = tk.StringVar(value=saved_folder or initial_folder.label)
        self.preset = tk.StringVar(value=str(saved.get("preset") or "Gmail"))
        self.host = tk.StringVar(value=str(saved.get("host") or "imap.gmail.com"))
        self.port = tk.StringVar(value=str(saved.get("port") or "993"))
        security_value = str(saved.get("security") or "ssl")
        self.security = tk.StringVar(value=SECURITY_LABELS.get(security_value, "SSL/TLS"))
        self.email = tk.StringVar(value=str(saved.get("username") or saved.get("email") or ""))
        self.password = tk.StringVar()
        self.spam_folder = tk.StringVar(value=str(saved.get("spam_folder") or ""))
        self.trash_folder = tk.StringVar(value=str(saved.get("trash_folder") or ""))
        self.credentials = tk.StringVar(value=str(saved.get("credentials") or ""))

        body = ttk.Frame(self, padding=14)
        body.grid(row=0, column=0, sticky="nsew")

        ttk.Label(body, text="Connection mode").grid(row=0, column=0, sticky="w")
        mode = ttk.Combobox(
            body,
            textvariable=self.mode,
            values=("Demo Mode", "Gmail (Google sign-in)", IMAP_MODE),
            state="readonly",
            width=36,
        )
        mode.grid(row=0, column=1, columnspan=2, sticky="ew", pady=4)
        mode.bind("<<ComboboxSelected>>", lambda _e: self._sync_fields())

        ttk.Label(body, text="Folder").grid(row=1, column=0, sticky="w")
        ttk.Combobox(
            body,
            textvariable=self.folder,
            values=("Inbox", "Spam"),
            state="readonly",
            width=36,
        ).grid(row=1, column=1, columnspan=2, sticky="ew", pady=4)

        self.imap_widgets: list[tk.Widget] = []
        self.preset_label = ttk.Label(body, text="Provider preset")
        self.preset_combo = ttk.Combobox(
            body,
            textvariable=self.preset,
            values=tuple(IMAP_PRESETS.keys()),
            state="readonly",
            width=36,
        )
        self.preset_combo.bind("<<ComboboxSelected>>", lambda _e: self._apply_preset())
        self.host_label = ttk.Label(body, text="IMAP Host")
        self.host_entry = ttk.Entry(body, textvariable=self.host, width=38)
        self.port_label = ttk.Label(body, text="Port")
        self.port_entry = ttk.Entry(body, textvariable=self.port, width=10)
        self.security_label = ttk.Label(body, text="Security")
        self.security_combo = ttk.Combobox(
            body,
            textvariable=self.security,
            values=("SSL/TLS", "STARTTLS"),
            state="readonly",
            width=16,
        )
        self.imap_email_label = ttk.Label(body, text="Username / Email")
        self.imap_email_entry = ttk.Entry(body, textvariable=self.email, width=38)
        self.imap_pass_label = ttk.Label(body, text="Password / App Password")
        self.imap_pass_entry = ttk.Entry(body, textvariable=self.password, show="•", width=38)
        self.spam_label = ttk.Label(body, text="Spam folder (optional)")
        self.spam_entry = ttk.Entry(body, textvariable=self.spam_folder, width=38)
        self.trash_label = ttk.Label(body, text="Trash folder (optional)")
        self.trash_entry = ttk.Entry(body, textvariable=self.trash_folder, width=38)
        self.imap_widgets = [
            self.preset_label,
            self.preset_combo,
            self.host_label,
            self.host_entry,
            self.port_label,
            self.port_entry,
            self.security_label,
            self.security_combo,
            self.imap_email_label,
            self.imap_email_entry,
            self.imap_pass_label,
            self.imap_pass_entry,
            self.spam_label,
            self.spam_entry,
            self.trash_label,
            self.trash_entry,
        ]

        self.oauth_label = ttk.Label(body, text="credentials.json")
        self.oauth_entry = ttk.Entry(body, textvariable=self.credentials, width=30)
        self.oauth_browse = ttk.Button(body, text="Browse…", command=self._browse)

        self.hint = ttk.Label(body, text="", wraplength=460, justify="left")
        self.hint.grid(row=12, column=0, columnspan=3, sticky="w", pady=(8, 4))

        buttons = ttk.Frame(body)
        buttons.grid(row=13, column=0, columnspan=3, sticky="e", pady=(10, 0))
        ttk.Button(buttons, text="Cancel", command=self._cancel).pack(side="right", padx=(6, 0))
        ttk.Button(buttons, text="Connect", command=self._ok).pack(side="right")
        ttk.Button(buttons, text="Forget saved account", command=self._forget).pack(side="left")

        if not self._saved_host:
            self._apply_preset()
        self._sync_fields()
        self.bind("<Return>", lambda _e: self._ok())
        self.bind("<Escape>", lambda _e: self._cancel())
        self.protocol("WM_DELETE_WINDOW", self._cancel)
        self.update_idletasks()
        # wait_visibility() blocks forever when the parent Tk root is withdrawn
        # (headless tests). Only wait when this dialog is actually mapped.
        if self.winfo_viewable():
            self.wait_visibility()
        try:
            self.focus()
        except tk.TclError:
            pass

    def _browse(self) -> None:
        path = filedialog.askopenfilename(
            parent=self,
            title="Select Desktop OAuth credentials.json",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
        )
        if path:
            self.credentials.set(path)

    def _apply_preset(self) -> None:
        preset = IMAP_PRESETS.get(self.preset.get()) or IMAP_PRESETS["Custom IMAP"]
        if self.preset.get() != "Custom IMAP":
            self.host.set(preset["host"])
            self.port.set(str(preset["port"]))
            self.security.set(SECURITY_LABELS.get(preset["security"], "SSL/TLS"))

    def _sync_fields(self) -> None:
        for widget in (*self.imap_widgets, self.oauth_label, self.oauth_entry, self.oauth_browse):
            widget.grid_forget()
        mode = self.mode.get()
        if mode.startswith("IMAP"):
            self.preset_label.grid(row=2, column=0, sticky="w")
            self.preset_combo.grid(row=2, column=1, columnspan=2, sticky="ew", pady=3)
            self.host_label.grid(row=3, column=0, sticky="w")
            self.host_entry.grid(row=3, column=1, columnspan=2, sticky="ew", pady=3)
            self.port_label.grid(row=4, column=0, sticky="w")
            self.port_entry.grid(row=4, column=1, sticky="w", pady=3)
            self.security_label.grid(row=5, column=0, sticky="w")
            self.security_combo.grid(row=5, column=1, sticky="w", pady=3)
            self.imap_email_label.grid(row=6, column=0, sticky="w")
            self.imap_email_entry.grid(row=6, column=1, columnspan=2, sticky="ew", pady=3)
            self.imap_pass_label.grid(row=7, column=0, sticky="w")
            self.imap_pass_entry.grid(row=7, column=1, columnspan=2, sticky="ew", pady=3)
            self.spam_label.grid(row=8, column=0, sticky="w")
            self.spam_entry.grid(row=8, column=1, columnspan=2, sticky="ew", pady=3)
            self.trash_label.grid(row=9, column=0, sticky="w")
            self.trash_entry.grid(row=9, column=1, columnspan=2, sticky="ew", pady=3)
            self.hint.configure(
                text=(
                    "Choose a provider preset or Custom IMAP. Host, port, and security stay editable. "
                    "Leave Spam/Trash blank to auto-detect folders. The password is never logged."
                )
            )
        elif mode.startswith("Gmail"):
            self.oauth_label.grid(row=2, column=0, sticky="w")
            self.oauth_entry.grid(row=2, column=1, sticky="ew", pady=4)
            self.oauth_browse.grid(row=2, column=2, padx=(6, 0))
            extra = ""
            if not oauth_packages_available():
                extra = (
                    "\nOptional Google packages are not installed. "
                    "Run: pip install -r requirements-oauth.txt"
                )
            self.hint.configure(
                text=(
                    "Recommended for Gmail, including very large mailboxes. Browse to the "
                    "Desktop credentials.json, then Connect. Google will ask to "
                    "“Read, compose, send, and permanently delete all your email from Gmail.” "
                    "This app never sends mail. A previous token.json from Gmail API mode "
                    "cannot be reused; sign in again if asked."
                    + extra
                )
            )
        else:
            self.hint.configure(
                text="Demo Mode uses a realistic offline mailbox so you can try every feature immediately."
            )

    def _ok(self) -> None:
        folder = FolderId.INBOX if self.folder.get() == "Inbox" else FolderId.SPAM
        mode = self.mode.get()
        payload = {"mode": mode, "folder": folder}
        if mode.startswith("IMAP"):
            if not self.host.get().strip() or not self.email.get().strip() or not self.password.get():
                messagebox.showerror(
                    "Missing details",
                    "Enter the IMAP host, username, and password.",
                    parent=self,
                )
                return
            try:
                port = int(self.port.get().strip())
            except ValueError:
                messagebox.showerror("Invalid port", "Port must be a number, for example 993.", parent=self)
                return
            payload.update(
                {
                    "username": self.email.get().strip(),
                    "email": self.email.get().strip(),
                    "password": self.password.get(),
                    "host": self.host.get().strip(),
                    "port": port,
                    "security": normalize_security(SECURITY_VALUES.get(self.security.get(), "ssl")),
                    "spam_folder": self.spam_folder.get().strip(),
                    "trash_folder": self.trash_folder.get().strip(),
                }
            )
        elif mode.startswith("Gmail"):
            path = self.credentials.get().strip()
            if not path or not Path(path).is_file():
                messagebox.showerror(
                    "credentials.json required",
                    "Browse to your Desktop OAuth credentials.json file.",
                    parent=self,
                )
                return
            payload["credentials"] = path
        self.password.set("")
        self.result = payload
        self.destroy()

    def _forget(self) -> None:
        self.password.set("")
        self.forgot = True
        self.result = None
        self.destroy()

    def _cancel(self) -> None:
        self.password.set("")
        self.result = None
        self.destroy()


class DeleteConfirmDialog(tk.Toplevel):
    """Ask whether to delete indexed mail or every server-side match."""

    def __init__(
        self,
        master: tk.Misc,
        senders: list[str],
        loaded_count: int,
        loaded_bytes: int,
        folder_label: str,
        mode: DeleteMode,
        keep_count: int = 0,
        keep_bytes: int = 0,
    ) -> None:
        super().__init__(master)
        self.title("Confirm deletion")
        self.resizable(False, False)
        self.result: Optional[DeleteScope] = None
        self.transient(master)
        self.grab_set()
        self.scope = tk.StringVar(value=DeleteScope.LOADED.value)

        body = ttk.Frame(self, padding=14)
        body.pack(fill="both", expand=True)

        action = "moved to Trash" if mode is DeleteMode.TRASH else "PERMANENTLY DELETED (irreversible)"
        ttk.Label(body, text="Selected sender(s):", font=("Segoe UI", 10, "bold")).pack(anchor="w")
        sender_box = tk.Text(body, height=min(8, max(3, len(senders))), width=64, wrap="word")
        sender_box.pack(fill="x", pady=(4, 8))
        sender_box.insert("1.0", "\n".join(senders))
        sender_box.configure(state="disabled")

        ttk.Label(
            body,
            text=f"Folder: {folder_label}\nAction: messages will be {action}.",
            justify="left",
        ).pack(anchor="w", pady=(0, 8))

        keep_line = ""
        if keep_count:
            keep_line = (
                f"\nKeeping {keep_count} checked message(s) "
                f"({format_size_mb(keep_bytes)}). Those messages will not be deleted."
            )
        ttk.Label(
            body,
            text=(
                f"Will delete {loaded_count} indexed message(s) totaling {format_size_mb(loaded_bytes)}."
                f"{keep_line}"
            ),
            justify="left",
        ).pack(anchor="w", pady=(0, 8))

        ttk.Radiobutton(
            body,
            text=(
                f"Delete the currently indexed emails from the selected sender(s) "
                f"({loaded_count} messages, {format_size_mb(loaded_bytes)})"
            ),
            variable=self.scope,
            value=DeleteScope.LOADED.value,
        ).pack(anchor="w")
        ttk.Radiobutton(
            body,
            text=(
                "Find and delete ALL emails from the selected sender(s) in the current folder "
                "(server-side search; exact count is confirmed next; kept messages stay)"
            ),
            variable=self.scope,
            value=DeleteScope.ALL_IN_FOLDER.value,
        ).pack(anchor="w", pady=(4, 8))

        if mode is DeleteMode.PERMANENT:
            ttk.Label(
                body,
                text="Permanent delete cannot be undone.",
                foreground="#b3261e",
            ).pack(anchor="w", pady=(0, 8))

        buttons = ttk.Frame(body)
        buttons.pack(fill="x")
        ttk.Button(buttons, text="Cancel", command=self._cancel).pack(side="right", padx=(6, 0))
        ttk.Button(buttons, text="Continue", command=self._ok).pack(side="right")
        self.bind("<Escape>", lambda _e: self._cancel())
        self.protocol("WM_DELETE_WINDOW", self._cancel)

    def _ok(self) -> None:
        self.result = DeleteScope(self.scope.get())
        self.destroy()

    def _cancel(self) -> None:
        self.result = None
        self.destroy()


def confirm_exact_delete(
    master: tk.Misc,
    senders: list[str],
    count: int,
    size_bytes: int,
    mode: DeleteMode,
    folder_label: str,
    keep_count: int = 0,
    size_unknown: int = 0,
) -> bool:
    action = "moved to Trash" if mode is DeleteMode.TRASH else "PERMANENTLY DELETED"
    sender_lines = "\n".join(f"  • {item}" for item in senders)
    warning = ""
    if mode is DeleteMode.PERMANENT:
        warning = "\n\nThis cannot be undone."
    keep_line = ""
    if keep_count:
        keep_line = f"Keeping {keep_count} checked message(s). Those will not be deleted.\n\n"
    if size_unknown:
        size_text = (
            f"Delete {count} email(s) from {folder_label}?\n"
            f"The total size could not be fully determined "
            f"({size_unknown} message(s) had no size)."
        )
    else:
        size_text = (
            f"Delete {count} email(s) totaling {format_size_mb(size_bytes)} "
            f"from {folder_label}?"
        )
    return messagebox.askyesno(
        "Delete messages?",
        (
            f"{size_text}\n\n"
            f"{keep_line}"
            f"Senders:\n{sender_lines}\n\n"
            f"These messages will be {action}.{warning}"
        ),
        parent=master,
        icon="warning" if mode is DeleteMode.PERMANENT else "question",
    )
