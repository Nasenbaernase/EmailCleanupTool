@echo off
REM Run Email Cleanup Tool with the installed Python interpreter.
REM Use this when you do not want to build EmailCleanupTool.exe.

setlocal
cd /d "%~dp0"

where python >nul 2>&1
if errorlevel 1 (
    echo Python was not found on PATH.
    echo Install Python 3.10+ from https://www.python.org/downloads/
    echo and check "Add python.exe to PATH" plus the tcl/tk option.
    pause
    exit /b 1
)

python -m email_cleanup_tool %*
if errorlevel 1 pause
endlocal
