import re
import tomllib
from pathlib import Path


def test_cli_install_commands_pin_project_release():
    root = Path(__file__).resolve().parents[1]
    version = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    expected = f"git+https://github.com/deepbluemoon/mneme@v{version}"
    for name in ("skills/mneme/SKILL.md", "README.md", "README.ko.md", "docs/INSTALL.md", "docs/INSTALL.ko.md"):
        text = (root / name).read_text(encoding="utf-8")
        commands = re.findall(r"uv tool install ([^\s`]+)", text)
        assert set(commands) == {expected}, name
