@echo off
REM Build a standalone windowed EmailCleanupTool.exe on Windows.
REM Run this from Explorer (double-click) or from a Command Prompt.

setlocal EnableExtensions
cd /d "%~dp0\.."

echo.
echo === Email Cleanup Tool: Windows EXE build ===
echo Project folder: %CD%
echo.

where python >nul 2>&1
if errorlevel 1 (
    echo Python was not found on PATH.
    echo Install Python 3.10+ from https://www.python.org/downloads/
    echo and check "Add python.exe to PATH" plus the tcl/tk option.
    exit /b 1
)

if not exist ".venv-build\Scripts\python.exe" (
    echo Creating local build virtual environment .venv-build ...
    python -m venv .venv-build
    if errorlevel 1 (
        echo Failed to create .venv-build
        exit /b 1
    )
)

call ".venv-build\Scripts\activate.bat"
if errorlevel 1 (
    echo Failed to activate .venv-build
    exit /b 1
)

echo Upgrading pip ...
python -m pip install --upgrade pip
if errorlevel 1 exit /b 1

echo Installing app requirements, optional Google sign-in packages, and PyInstaller ...
python -m pip install -r requirements.txt
python -m pip install -r requirements-oauth.txt
python -m pip install pyinstaller
if errorlevel 1 (
    echo Package install failed.
    exit /b 1
)

echo.
echo Running PyInstaller ...
pyinstaller --clean --noconfirm packaging\email_cleanup_tool.spec
if errorlevel 1 (
    echo PyInstaller failed.
    exit /b 1
)

echo.
echo Build finished.
echo Standalone executable:
echo     %CD%\dist\EmailCleanupTool.exe
echo.
echo Double-click dist\EmailCleanupTool.exe to start the app.
echo Keep credentials.json next to the exe, or Browse to it in Gmail Google sign-in mode.
echo.
pause
endlocal
