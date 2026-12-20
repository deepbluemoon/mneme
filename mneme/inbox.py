"""Durable local queue and append-only inbox (D15, D17)."""
import hashlib
import os
import stat
import time
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path

from .device import atomic_write, device_id, local_lock, sync_dir
from .envelope import MAX_LINE, UUID7, encode
from .home import home, local_dir
from .lock import wait_local_lock

QUEUE_TEMP_MAX_AGE = 3600


def quarantine(local: Path, path: str, number: int, raw: bytes, *, reason=None):
    digest = hashlib.sha256(raw).hexdigest()
    key = hashlib.sha256(f"{path}:{number}:{digest}".encode()).hexdigest()
    entry = {"path": path, "line": number, "sha256": digest}
    if reason is not None:
        entry["reason"] = reason
    target = local / "quarantine" / f"{key}.json"
    if target.exists():
        return False
    atomic_write(target, encode(entry))
    return True


def _append(path: Path, line: bytes) -> None:
    path.touch(mode=0o600, exist_ok=True)
    with path.open("rb+") as file:
        end = file.seek(0, os.SEEK_END)
        file.seek(max(0, end - MAX_LINE - 2))
        tail = file.read()
        duplicate = tail == line or tail.endswith(b"\n" + line)
        if tail and not tail.endswith(b"\n"):
            # Register the partial append before exposing its closing LF.
            file.seek(0)
            for number, existing in enumerate(file, 1):
                pass
            quarantine(local_dir(), path.relative_to(home()).as_posix(), number, existing)
            file.write(b"\n")
        if not duplicate:
            file.write(line)
        file.flush()
        os.fsync(file.fileno())
    sync_dir(path.parent)


def append(envelope: dict) -> str:
    """Queue a validated, redacted envelope, then try to drain the queue."""
    return flush(enqueue(envelope))


def enqueue(envelope: dict) -> Path:
    root = local_dir()
    queue = root / "queue"
    ident = envelope["id"]
    if UUID7.fullmatch(ident) is None:
        raise ValueError("invalid queue id")
    pending = queue / f"{ident}.json"
    line = encode(envelope) + b"\n"
    with local_lock(root / "queue.lock", blocking=True):
        if pending.exists():
            if pending.read_bytes() != line:
                raise ValueError("conflicting queued envelope")
        else:
            atomic_write(pending, line)
        sync_dir(root)
    return pending


def _clean_queue_temps(queue: Path) -> None:
    candidates = list(queue.glob("tmp*"))
    if not candidates:
        return
    cutoff = time.time() - QUEUE_TEMP_MAX_AGE
    with local_lock(queue.parent / "queue.lock", blocking=True):
        for path in candidates:
            with suppress(OSError):
                info = path.lstat()
                if stat.S_ISREG(info.st_mode) and info.st_mtime < cutoff:
                    path.unlink()


def flush(pending: Path, *, lock_timeout: float | None = None) -> str:
    queue = pending.parent
    root = queue.parent
    try:
        path = root / "inbox.lock"
        with (local_lock(path, blocking=True) if lock_timeout is None else wait_local_lock(path, lock_timeout)):
            inbox = home() / "inbox" / device_id()
            legacy = sorted(queue.glob("????-??-??.*.json"))
            current = sorted(item for item in queue.glob("*.json") if UUID7.fullmatch(item.stem))
            for item in legacy + current:
                date = datetime.now(UTC).date().isoformat()
                _append(inbox / f"{date}.jsonl", item.read_bytes())
                with local_lock(root / "queue.lock", blocking=True):
                    item.unlink()
                    sync_dir(queue)
            _clean_queue_temps(queue)
    except OSError:
        return "queued" if pending.exists() else "accepted"
    return "accepted"
