"""Packaging files required for the Windows standalone build."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_windows_packaging_files_exist_and_are_windowed():
    spec = (ROOT / "packaging" / "email_cleanup_tool.spec").read_text(encoding="utf-8")
    build = (ROOT / "scripts" / "build_windows_exe.bat").read_text(encoding="utf-8")
    runner = (ROOT / "run_windows.bat").read_text(encoding="utf-8")

    assert "console=False" in spec
    assert "EmailCleanupTool" in spec
    assert "googleapiclient" not in spec
    assert "google_auth_oauthlib" in spec
    assert "tkinter" in spec

    assert "pyinstaller --clean --noconfirm packaging\\email_cleanup_tool.spec" in build
    assert "requirements-oauth.txt" in build
    assert "dist\\EmailCleanupTool.exe" in build
    assert ".venv-build" in build

    assert "python -m email_cleanup_tool" in runner
