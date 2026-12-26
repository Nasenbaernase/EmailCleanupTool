#!/usr/bin/env bash
# Launcher for Linux / macOS terminals.
cd "$(dirname "$0")"
exec python3 -m email_cleanup_tool "$@"
