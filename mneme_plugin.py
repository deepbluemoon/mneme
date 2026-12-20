"""Run the bundled mneme source with Python 3.11 or newer."""
import sys
from contextlib import redirect_stdout
from os import devnull
from pathlib import Path

if sys.version_info < (3, 11):
    sys.exit("mneme needs Python 3.11 or newer. Run uv python find '>=3.11' in the agent's environment.")

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mneme.cli import main, utf8_stdio

utf8_stdio()


if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["maintenance"]:
        from mneme.capture import capture_disabled

        if not capture_disabled():
            with open(devnull, "w", encoding="utf-8") as sink, redirect_stdout(sink):
                main(["import", "--all", "--incremental"])
                main(["ingest", "--once"])
                main(["compact", "--auto"])
    elif args[:1] == ["hook-worker"]:
        from mneme.hooks import hook_worker

        sys.exit(hook_worker(args[1:]))
    else:
        sys.exit(main(args))
