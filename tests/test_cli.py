from mneme.cli import main


def test_unknown_command_returns_usage_code():
    assert main([]) == 2
    assert main(["nope"]) == 2
