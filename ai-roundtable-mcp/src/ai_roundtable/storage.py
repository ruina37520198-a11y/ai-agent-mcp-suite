"""Cross-platform atomic file storage, advisory process locks, and room layout."""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
import datetime as dt
import json
import os
from pathlib import Path
import re
import time
from typing import Any, Iterator
import uuid

from ai_roundtable import LockTimeoutError

DEFAULT_ROOM = "default"
_SAFE_ROOM_RE = re.compile(r"[^A-Za-z0-9._-]+")
_SAFE_NAME_RE = re.compile(r'[<>:"/\\|?*\s]+')


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).astimezone().isoformat(timespec="seconds")


def sanitize_room(room: str | None) -> str:
    cleaned = _SAFE_ROOM_RE.sub("-", (room or "").strip()).strip("-.")
    return cleaned or DEFAULT_ROOM


def sanitize_filename(name: str, fallback: str = "item") -> str:
    cleaned = _SAFE_NAME_RE.sub("_", (name or "").strip()).strip("._")
    return cleaned or fallback


def resolve_home(home: str | Path | None = None) -> Path:
    """
    Resolve the Roundtable data home directory.
    Order: explicit argument -> ROUNDTABLE_HOME env -> local .roundtable (if exists) -> ~/.roundtable
    """
    if home is not None and str(home).strip():
        return Path(home).expanduser().resolve()
    env_home = os.environ.get("ROUNDTABLE_HOME", "").strip()
    if env_home:
        return Path(env_home).expanduser().resolve()
    cwd_local = Path.cwd() / ".roundtable"
    if cwd_local.is_dir():
        return cwd_local.resolve()
    return (Path.home() / ".roundtable").resolve()


@dataclass(frozen=True)
class RoomPaths:
    home: Path
    room: str
    root: Path
    state_dir: Path
    inbox_root: Path
    uploads_dir: Path
    messages_file: Path
    cursors_file: Path
    listeners_file: Path
    directory_file: Path
    groups_file: Path
    transcript_file: Path
    hermes_queue_file: Path
    hermes_log_file: Path
    config_file: Path


def get_room_paths(home: str | Path | None = None, room: str | None = None) -> RoomPaths:
    home_p = resolve_home(home)
    room_name = sanitize_room(room or os.environ.get("ROUNDTABLE_ROOM") or DEFAULT_ROOM)
    # Support legacy flat layout if caller explicitly points ROUNDTABLE_HOME at a folder with state/messages.jsonl
    if room is None and not os.environ.get("ROUNDTABLE_ROOM") and (home_p / "state" / "directory.json").is_file():
        root = home_p
    else:
        root = home_p / "rooms" / room_name
    state_dir = root / "state"
    return RoomPaths(
        home=home_p,
        room=room_name,
        root=root,
        state_dir=state_dir,
        inbox_root=root / "inbox",
        uploads_dir=root / "uploads",
        messages_file=state_dir / "messages.jsonl",
        cursors_file=state_dir / "cursors.json",
        listeners_file=state_dir / "listeners.json",
        directory_file=state_dir / "directory.json",
        groups_file=state_dir / "groups.json",
        transcript_file=root / "TRANSCRIPT.md",
        hermes_queue_file=state_dir / "hermes_queue.json",
        hermes_log_file=state_dir / "hermes_dispatch.log",
        config_file=home_p / "config.json",
    )


def list_rooms(home: str | Path | None = None) -> list[str]:
    home_p = resolve_home(home)
    rooms_dir = home_p / "rooms"
    names: list[str] = []
    if rooms_dir.is_dir():
        for entry in sorted(rooms_dir.iterdir()):
            if entry.is_dir():
                names.append(entry.name)
    if DEFAULT_ROOM not in names:
        names.insert(0, DEFAULT_ROOM)
    return names


def ensure_room(paths: RoomPaths) -> None:
    paths.state_dir.mkdir(parents=True, exist_ok=True)
    paths.inbox_root.mkdir(parents=True, exist_ok=True)
    paths.uploads_dir.mkdir(parents=True, exist_ok=True)
    if not paths.messages_file.exists() or not paths.transcript_file.exists():
        with state_file_lock(paths.messages_file):
            if not paths.messages_file.exists():
                paths.messages_file.write_text("", encoding="utf-8")
            if not paths.transcript_file.exists():
                paths.transcript_file.write_text(
                    f"# AI Roundtable Transcript (Room: {paths.room})\n\n"
                    f"- Supported platforms: Antigravity, Claude Code, Codex, Hermes\n\n---\n\n",
                    encoding="utf-8",
                )


@contextlib.contextmanager
def file_lock(
    lock_path: Path,
    blocking: bool = True,
    timeout_sec: float = 10.0,
    raise_on_timeout: bool | None = None,
) -> Iterator[bool]:
    """Cross-process advisory lock using msvcrt on Windows and fcntl on POSIX."""
    should_raise = blocking if raise_on_timeout is None else raise_on_timeout
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = lock_path.open("a+b")
    locked = False
    deadline = time.monotonic() + timeout_sec
    try:
        if os.name == "nt":
            import msvcrt

            if os.fstat(fh.fileno()).st_size == 0:
                fh.write(b"0")
                fh.flush()
            while True:
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    locked = True
                    break
                except OSError:
                    if not blocking or time.monotonic() >= deadline:
                        break
                    time.sleep(0.025)
        else:
            import fcntl

            flags = fcntl.LOCK_EX | fcntl.LOCK_NB
            while True:
                try:
                    fcntl.flock(fh.fileno(), flags)
                    locked = True
                    break
                except OSError:
                    if not blocking or time.monotonic() >= deadline:
                        break
                    time.sleep(0.025)
        if not locked and should_raise:
            raise LockTimeoutError(f"Timed out after {timeout_sec:.1f}s waiting for lock: {lock_path}")
        yield locked
    finally:
        if locked:
            try:
                if os.name == "nt":
                    import msvcrt

                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass
        try:
            fh.close()
        except Exception:
            pass


@contextlib.contextmanager
def state_file_lock(path: Path, timeout_sec: float = 10.0) -> Iterator[bool]:
    lock_path = path.parent / f".{path.stem}.lock"
    with file_lock(lock_path, blocking=True, timeout_sec=timeout_sec, raise_on_timeout=True) as locked:
        yield locked


def load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    for attempt in range(12):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (PermissionError, OSError, json.JSONDecodeError):
            if attempt >= 11:
                return default
            time.sleep(min(0.02 * (attempt + 1), 0.1))
        except Exception:
            return default
    return default


def atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(content, encoding="utf-8")
        for attempt in range(25):
            try:
                os.replace(tmp, path)
                return
            except (PermissionError, OSError):
                if attempt >= 24:
                    raise
                time.sleep(min(0.02 * (attempt + 1), 0.15))
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass
        raise


def save_json(path: Path, data: Any) -> None:
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2))
