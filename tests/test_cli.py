"""CLI parser and demo pre-loader (no network)."""

from email_cleanup_tool.cli import build_parser, main


def test_parser_default_folder_is_inbox():
    parser = build_parser()
    args = parser.parse_args(["--preload", "--backend", "demo"])
    assert args.folder == "INBOX"


def test_parser_preload_flags():
    parser = build_parser()
    args = parser.parse_args(
        ["--preload", "--backend", "demo", "--folder", "SPAM", "--page-size", "250"]
    )
    assert args.preload is True
    assert args.backend == "demo"
    assert args.folder == "SPAM"
    assert args.page_size == 250


def test_demo_preload_writes_cache(tmp_path, capsys):
    cache = tmp_path / "preload.sqlite"
    code = main(
        [
            "--preload",
            "--backend",
            "demo",
            "--folder",
            "SPAM",
            "--cache",
            str(cache),
            "--page-size",
            "10",
        ]
    )
    assert code == 0
    assert cache.exists()
    out = capsys.readouterr().out
    assert "Indexed" in out
