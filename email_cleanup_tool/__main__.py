"""Allow `python -m email_cleanup_tool` and double-click launchers."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
