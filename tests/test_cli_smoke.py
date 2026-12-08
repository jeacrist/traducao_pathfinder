from src.cli import build_parser


def test_parser_builds():
    parser = build_parser()
    args = parser.parse_args(["status"])
    assert args.command == "status"


def test_parser_requires_subcommand():
    parser = build_parser()
    try:
        parser.parse_args([])
    except SystemExit:
        return
    raise AssertionError("expected SystemExit without a subcommand")