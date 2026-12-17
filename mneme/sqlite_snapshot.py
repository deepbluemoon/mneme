"""Read live SQLite history without opening SQLite in the source directory."""
import shutil
import sqlite3
import tempfile
from contextlib import closing, contextmanager
from pathlib import Path

from .home import local_dir

SNAPSHOT_TRIES = 3


def _signature(*paths):
    signature = []
    for path in paths:
        try:
            stat = path.stat()
        except FileNotFoundError:
            signature.append(None)
        else:
            signature.append((stat.st_size, stat.st_mtime_ns))
    return signature


@contextmanager
def sqlite_snapshot(path):
    wal = path.with_name(path.name + "-wal")
    local = local_dir()
    local.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=local) as tmp:
        copy = Path(tmp) / path.name
        copy_wal = copy.with_name(wal.name)
        for _ in range(SNAPSHOT_TRIES):
            if path.is_symlink() or wal.is_symlink():
                raise OSError("symlinked SQLite source")
            before = _signature(path, wal)
            try:
                shutil.copyfile(path, copy)
                if before[1] is not None:
                    shutil.copyfile(wal, copy_wal)
                else:
                    copy_wal.unlink(missing_ok=True)
            except FileNotFoundError:
                if _signature(path, wal) == before:
                    raise
                continue
            if _signature(path, wal) == before:
                with closing(sqlite3.connect(copy)) as db:
                    yield db
                return
    raise TimeoutError("SQLite source kept changing during copy")
