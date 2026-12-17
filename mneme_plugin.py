"""Run the bundled mneme source with Python 3.11 or newer."""
import sys
from pathlib import Path

if sys.version_info < (3, 11):
    sys.exit("The mneme plugin requires Python 3.11 or newer (python3).")

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mneme.cli import main, utf8_stdio

utf8_stdio()


if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["maintenance"]:
        from mneme.capture import capture_disabled

        if not capture_disabled():
            for command in (["import", "--all", "--incremental"], ["ingest", "--once"], ["compact", "--auto"]):
                main(command)
    elif args[:1] == ["hook-worker"]:
        from mneme.hooks import _run_hook

        sys.exit(_run_hook(args[1:], set_alarm=False))
    else:
        sys.exit(main(args))
