"""Installation identity and local file operations (D13)."""
import hashlib
import os
import platform
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path

from .home import home, local_dir


def sync_dir(path: Path) -> None:
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temp = Path(file.name)
        try:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
            file.close()
            os.replace(temp, path)
            sync_dir(path.parent)
        finally:
            temp.unlink(missing_ok=True)


@contextmanager
def local_lock(path: Path, *, blocking: bool = False):
    """Serialize processes using a lock outside the sync folder."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("ab") as file:
        if os.name == "nt":
            import msvcrt

            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(file, fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Closing the descriptor releases the lock, including after process exit.
        yield


def device_id() -> str:
    identity = local_dir() / "device_id"
    fingerprint_path = identity.with_name("device_fingerprint")
    with local_lock(local_dir() / "device.lock", blocking=True):
        try:
            current = identity.read_text(encoding="ascii").strip()
        except (FileNotFoundError, UnicodeError):
            current = ""
        if len(current) != 32 or any(ch not in "0123456789abcdef" for ch in current):
            current = uuid.uuid4().hex
        owner = home() / "inbox" / current / ".owner"
        owner_fingerprint = owner.read_bytes().strip() if owner.exists() else None
        try:
            fingerprint = fingerprint_path.read_bytes().strip()
        except FileNotFoundError:
            node = uuid.getnode()
            if node & (1 << 40):
                fingerprint = hashlib.sha256(uuid.uuid4().bytes).hexdigest().encode()
            else:
                legacy = hashlib.sha256(f"{platform.node()}:{node:012x}".encode()).hexdigest().encode()
                fingerprint = legacy if owner_fingerprint == legacy else hashlib.sha256(
                    node.to_bytes(6)
                ).hexdigest().encode()
            atomic_write(fingerprint_path, fingerprint + b"\n")
        if owner_fingerprint is not None and owner_fingerprint != fingerprint:
            current = uuid.uuid4().hex
            owner = home() / "inbox" / current / ".owner"
        if not owner.exists():
            atomic_write(owner, fingerprint + b"\n")
            sync_dir(owner.parent.parent)
            sync_dir(home())
        if not identity.exists() or identity.read_bytes().strip() != current.encode():
            atomic_write(identity, current.encode() + b"\n")
        return current
