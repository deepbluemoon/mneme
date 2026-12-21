import tomllib
from pathlib import Path

from mneme.cli import main


def test_unknown_command_returns_usage_code():
    assert main([]) == 2
    assert main(["nope"]) == 2


def test_version_flags_match_package_version(capsys):
    project = Path(__file__).resolve().parents[1] / "pyproject.toml"
    release = tomllib.loads(project.read_text(encoding="utf-8"))["project"]["version"]
    for flag in ("--version", "-V"):
        assert main([flag]) == 0
        assert capsys.readouterr().out == f"mneme {release}\n"
