@echo off
REM Double-click launcher for Windows.
cd /d "%~dp0"
python -m email_cleanup_tool %*
if errorlevel 1 pause
