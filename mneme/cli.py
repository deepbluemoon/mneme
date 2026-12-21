"""`mneme <명령>` 진입점. 명령마다 담당 모듈의 main(argv) -> int 를 부른다.

새 명령은 COMMANDS에 한 줄 추가한다. 모듈은 실행할 때만 불러와 hook 시작 시간을 줄인다.
"""
import importlib
import os
import sys
from pathlib import Path

COMMANDS = {
    "record": "mneme.capture:record_main",   # codex2 (T015)
    "import": "mneme.importer:import_main",
    "setup": "mneme.setup:setup_main",
    "hook": "mneme.hooks:hook_main",         # codex2 (T015)
    "install": "mneme.hooks:install_main",   # codex2 (T015)
    "ingest": "mneme.ingest:ingest_main",    # codex (T014)
    "status": "mneme.status:status_main",    # codex (T016)
    "context": "mneme.loader:context_main",  # codex (T016)
    "mcp": "mneme.mcp:main",
    "search": "mneme.query:search_main",
    "timeline": "mneme.query:timeline_main",
    "get": "mneme.query:get_main",
    "compact": "mneme.compact:compact_main", # max (T022)
    "reclassify": "mneme.reclassify:reclassify_main",
    "project": "mneme.aliases:project_main",
    "forget": "mneme.reclassify:forget_main",
    "rebuild": "mneme.ops:rebuild_main",     # max (T025)
    "verify": "mneme.ops:verify_main",       # max (T025)
    "doctor": "mneme.ops:doctor_main",       # max (T025)
}


def child_command(module, *args):
    launcher = Path(__file__).resolve().parents[1] / "mneme_plugin.py"
    if Path(sys.argv[0]).resolve() == launcher:
        worker_args = ("hook-worker", *args) if module == "mneme.hooks" else args
        return [sys.executable, "-I", "-B", str(launcher), *worker_args]
    return [sys.executable, "-m", module, *args]


def utf8_stdio() -> None:
    """Use UTF-8 for stdin/stdout/stderr regardless of the OS locale (e.g. cp949 on Korean Windows)."""
    for name in ("stdin", "stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is not None and hasattr(stream, "reconfigure") and (
            (stream.encoding or "").lower().replace("-", "") != "utf8" or (os.name == "nt" and name != "stdin")
        ):
            stream.reconfigure(encoding="utf-8", errors="strict" if name == "stdin" else "replace",
                               newline=None if name == "stdin" else "\n")


def main(argv=None) -> int:
    utf8_stdio()
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) == 1 and argv[0] in ("--version", "-V"):
        project = Path(__file__).resolve().parents[1] / "pyproject.toml"
        if project.is_file():
            import tomllib

            with project.open("rb") as source:
                release = tomllib.load(source)["project"]["version"]
        else:
            from importlib.metadata import version

            release = version("mneme")
        print(f"mneme {release}")
        return 0
    if not argv or argv[0] not in COMMANDS:
        print("usage: mneme [-V | --version | {" + ",".join(COMMANDS) + "} ...]", file=sys.stderr)
        return 2
    mod, fn = COMMANDS[argv[0]].split(":")
    return getattr(importlib.import_module(mod), fn)(argv[1:])


if __name__ == "__main__":
    sys.exit(main())
