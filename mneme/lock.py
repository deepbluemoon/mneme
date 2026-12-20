"""단일 기기의 writer lease (D12)."""
import errno
import json
import os
import re
import tempfile
import time
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass, replace
from importlib.util import find_spec
from pathlib import Path

from .store import active_number, sync_dir


# shortcut: standalone writer fallback until T015's shared device lock is available.
@contextmanager
def _standalone_lock(path: Path):
    with path.open("ab") as file:
        if os.name == "nt":
            import msvcrt

            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


if find_spec("mneme.device"):
    from .device import local_lock
else:
    local_lock = _standalone_lock


def local_lock_busy(error: OSError) -> bool:
    return error.errno in (errno.EAGAIN, errno.EWOULDBLOCK) or (os.name == "nt" and error.errno == errno.EACCES)


@contextmanager
def wait_local_lock(path: Path, timeout: float | None):
    """Retry only acquisition so failures inside the lock propagate."""
    deadline = None if timeout is None else time.monotonic() + timeout
    with ExitStack() as stack:
        while True:
            try:
                stack.enter_context(local_lock(path))
            except OSError as error:
                remaining = 0.05 if deadline is None else deadline - time.monotonic()
                if not local_lock_busy(error) or remaining <= 0:
                    raise
                time.sleep(min(0.05, remaining))
            else:
                break
        yield


def can_take_over(now: float, heartbeat: float, ttl: float) -> bool:
    return now >= heartbeat + 4 * ttl


def lease_priority(epoch: int, device_id: str) -> tuple[int, str]:
    return -epoch, device_id


def periodic_check(check):
    """Check during a long scan without reading the lease file for every line."""
    next_check = time.monotonic() + 1

    def checkpoint():
        nonlocal next_check
        now = time.monotonic()
        if now >= next_check:
            check()
            next_check = now + 1

    return checkpoint


def write_json(path: Path, value: dict) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temp = Path(file.name)
        try:
            file.write(json.dumps(value).encode())
            file.flush()
            os.fsync(file.fileno())
            file.close()
            os.replace(temp, path)
            sync_dir(path.parent)
        finally:
            temp.unlink(missing_ok=True)


@dataclass(frozen=True)
class Lease:
    device_id: str
    epoch: int
    heartbeat: float
    ttl: float


def _check_conflicts(root: Path) -> None:
    for path in root.glob("agent*lock*"):
        if not re.fullmatch(r"agent(0|[1-9][0-9]*)\.db\.lock", path.name) or path.is_symlink():
            raise ValueError("Writer lease conflict")


@contextmanager
def acquire(root: Path, local: Path, number: int | None, device_id: str, epoch=0, ttl=60, *, wait=False):
    """Hold the local process lock for the lifetime of the cloud lease."""
    writer = local / "writer.lock"
    with (wait_local_lock(writer, None) if wait else local_lock(writer)):
        if number is None:
            number = active_number(root) or 0
        path = root / f"agent{number}.db.lock"
        _check_conflicts(root)
        now = time.time()
        current = Lease(device_id, epoch, now, ttl)
        try:
            file = path.open("x", encoding="utf-8")
        except FileExistsError:
            previous = Lease(**json.loads(path.read_text(encoding="utf-8")))
            # shortcut: recover only this device's dead process; cross-device takeover is phase 2.
            identity = local / "device_id"
            same_installation = (
                previous.device_id == device_id and identity.is_file()
                and identity.read_text(encoding="ascii").strip() == device_id
            )
            if not same_installation or now < previous.heartbeat + previous.ttl:
                raise ValueError("Writer lease is already held") from None
            current = replace(current, epoch=max(epoch, previous.epoch))
            write_json(path, vars(current))
        else:
            with file:
                json.dump(vars(current), file)
                file.flush()
                os.fsync(file.fileno())
            sync_dir(root)

        def check_writer():
            nonlocal current
            _check_conflicts(root)
            now = time.time()
            if Lease(**json.loads(path.read_text(encoding="utf-8"))) != current or not (
                current.heartbeat <= now < current.heartbeat + current.ttl
            ):
                raise ValueError("Writer lease lost")
            if now >= current.heartbeat + current.ttl / 3:
                current = replace(current, heartbeat=now)
                write_json(path, vars(current))

        try:
            yield current, check_writer
        finally:
            with suppress(FileNotFoundError, ValueError, TypeError):
                if Lease(**json.loads(path.read_text(encoding="utf-8"))) == current:
                    path.unlink()
                    sync_dir(root)
