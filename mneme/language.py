"""Language settings shared by setup, Core, and compaction."""
import json
import locale
import os
import re
import sqlite3
import subprocess
import sys
from contextlib import closing

from . import home, lock, store

SUMMARY_HEADINGS = {
    "en": ("#### Metadata", "#### User requirements", "#### Problem → solution", "#### Reusable artifacts"),
    "ko": ("#### 메타데이터", "#### 사용자 요구사항", "#### 문제-해결", "#### 재사용 아티팩트"),
}


def read_settings(path):
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"skip": []}
    names = config.get("skip") if isinstance(config, dict) else None
    if not isinstance(names, list) or any(not isinstance(name, str) for name in names):
        raise ValueError("Invalid setup settings")
    return config


def _history_language() -> str | None:
    paths = [(int(match[1]), path) for path in home.home().glob("agent*.db")
             if (match := store.DB_NAME.fullmatch(path.name)) and not path.is_symlink()]
    for _, path in sorted(paths, reverse=True):
        try:
            with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
                columns = {row[1] for row in db.execute("PRAGMA table_info(records)")}
                style = "work_style" if "work_style" in columns else "NULL"
                rows = db.execute(f"""
                    SELECT substr(content, -4096), {style} FROM records
                    WHERE kind = 'summary' AND compact_no IS NOT NULL
                    ORDER BY compact_no DESC, created_at DESC, id DESC
                """)
                for row in rows:
                    # shortcut: estimate Korean from the letter ratio, revisit for more languages.
                    letters = [char for value in row if isinstance(value, str) for char in value if char.isalpha()]
                    if letters:
                        hangul = sum("가" <= char <= "힣" for char in letters)
                        return "ko" if hangul * 5 >= len(letters) else "en"
        except (OSError, sqlite3.Error):
            continue
    return None


def _system_language() -> str:
    name = os.environ.get("LC_ALL") or os.environ.get("LC_MESSAGES") or os.environ.get("LANG")
    if not name and sys.platform == "darwin":
        for key in ("AppleLanguages", "AppleLocale"):
            try:
                result = subprocess.run(["defaults", "read", "-g", key], capture_output=True,
                                        text=True, timeout=0.3, check=True)
            except (OSError, ValueError, subprocess.SubprocessError):
                continue
            name = result.stdout.split(",", 1)[0].strip('() \t\r\n"')
            if name:
                break
    elif not name and sys.platform == "win32":
        try:
            name = locale.getlocale()[0]
        except ValueError:
            pass
    code = re.split(r"[-_.@]", (name or "").lower(), maxsplit=1)[0]
    return "ko" if code in {"ko", "korean"} else "en"


def _saved_language(settings) -> str | None:
    saved = settings.get("lang")
    return saved if isinstance(saved, str) and saved in SUMMARY_HEADINGS else None


def ensure_language(settings, *, explicit=None) -> bool:
    """Set the persistent preference while the caller holds setup.lock."""
    saved = _saved_language(settings)
    if saved and (explicit is None or explicit == saved):
        return False
    settings["lang"] = explicit or _history_language() or _system_language()
    return True


def resolve_language(*, explicit=None, persist=True) -> str:
    override = os.environ.get("MNEME_LANG")
    if override in SUMMARY_HEADINGS:
        return override
    if explicit is not None:
        return explicit
    path = home.local_dir() / "setup.json"
    settings = {}
    try:
        if saved := _saved_language(read_settings(path)):
            return saved
        if not persist:
            ensure_language(settings)
            return settings["lang"]
        store.local_path(home.home(), path.parent)
        with lock.wait_local_lock(path.with_suffix(".lock"), timeout=0.5):
            settings = read_settings(path)
            if ensure_language(settings):
                lock.write_json(path, settings)
            return settings["lang"]
    except (OSError, ValueError, RecursionError):
        try:
            ensure_language(settings)
        except OSError:
            return _system_language()
        return settings["lang"]
