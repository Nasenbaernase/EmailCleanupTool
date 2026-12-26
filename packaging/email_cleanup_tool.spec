# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for a windowed Windows build of Email Cleanup Tool.

Build on Windows from the repository root:

    pyinstaller --clean --noconfirm packaging\\email_cleanup_tool.spec

The result is ``dist\\EmailCleanupTool.exe`` (no console window).
Optional Gmail API packages are bundled when they are installed in the
build environment so OAuth works inside the standalone executable.
"""

from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

# SPECPATH is provided by PyInstaller and points at this packaging/ folder.
ROOT = Path(SPECPATH).resolve().parent

# Stdlib GUI pieces that PyInstaller sometimes misses on a clean Windows venv.
hiddenimports = [
    "tkinter",
    "tkinter.ttk",
    "tkinter.filedialog",
    "tkinter.messagebox",
    "tkinter.font",
    "sqlite3",
    "email.mime.text",
    "email.header",
    "email.utils",
]

datas = []

# Optional OAuth stack. collect_* raises if a package is absent; Demo/IMAP
# builds still succeed, and OAuth is included when requirements-oauth.txt
# was installed before PyInstaller ran.
_OPTIONAL_PACKAGES = (
    "googleapiclient",
    "google_auth_oauthlib",
    "google.auth",
    "google.oauth2",
    "google.auth.transport",
    "httplib2",
)

for package in _OPTIONAL_PACKAGES:
    try:
        hiddenimports += collect_submodules(package)
    except Exception:
        pass
    try:
        datas += collect_data_files(package)
    except Exception:
        pass

# Discovery documents used by googleapiclient.discovery.build("gmail", "v1").
try:
    datas += collect_data_files("googleapiclient.discovery_cache")
except Exception:
    pass

a = Analysis(
    [str(ROOT / "run.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="EmailCleanupTool",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,  # windowed GUI: no black console behind the app
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
