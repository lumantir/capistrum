"""The journal: an append-only, hash-chained record of every call, decision, approval, result and undo.

Each line is a JSON object. Its `hash` is SHA-256 over the previous line's hash plus the line's own canonical
JSON (without the hash). Editing, removing or reordering any line breaks every hash after it, and
`capistrum verify` says where.

The chain proves the file was not altered after the fact by someone who cannot also rewrite every later hash.
On its own it does not stop someone with write access from rewriting the whole file: for that, copy the
latest hash somewhere else (a ticket, an e-mail, a printed page) from time to time.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Iterator

GENESIS = "0" * 64


def _canonical(entry: dict[str, Any]) -> bytes:
    body = {k: v for k, v in entry.items() if k != "hash"}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode("utf-8")


def entry_hash(prev: str, entry: dict[str, Any]) -> str:
    return hashlib.sha256(prev.encode("ascii") + _canonical(entry)).hexdigest()


def _last_line(fh) -> bytes | None:
    """The last non-empty line of an open binary file, read from the end."""
    fh.seek(0, os.SEEK_END)
    end = fh.tell()
    block, data = 4096, b""
    pos = end
    while pos > 0:
        step = min(block, pos)
        pos -= step
        fh.seek(pos)
        data = fh.read(step) + data
        lines = [x for x in data.split(b"\n") if x.strip()]
        if len(lines) >= 2 or (pos == 0 and lines):
            return lines[-1]
    return None


class _FileLock:
    """A cross-process lock on a side file, so the proxy and `capistrum undo` can write the same journal.
    The handle stays open; only the lock is taken and released, which keeps appends cheap on Windows."""

    def __init__(self, path: Path):
        self.fh = open(path, "a+b")

    def __enter__(self):
        if os.name == "nt":
            import msvcrt
            self.fh.seek(0)
            while True:
                try:
                    msvcrt.locking(self.fh.fileno(), msvcrt.LK_LOCK, 1)
                    break
                except OSError:
                    continue
        else:
            import fcntl
            fcntl.flock(self.fh.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        if os.name == "nt":
            import msvcrt
            self.fh.seek(0)
            msvcrt.locking(self.fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(self.fh.fileno(), fcntl.LOCK_UN)


class Journal:
    """Append-only. Every append re-reads the current tail under a file lock, so several writers (the proxy, a
    second proxy with the same policy, `capistrum undo`) keep one unbroken chain."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._filelock = _FileLock(self.path.with_name(self.path.name + ".lock"))
        self._fh = open(self.path, "a+b")
        self._prev = GENESIS

    @property
    def head(self) -> str:
        with self._lock, self._filelock:
            prev, _ = self._tail()
        return prev

    def _tail(self) -> tuple[str, int]:
        last = _last_line(self._fh)
        if last is None:
            return GENESIS, 0
        obj = json.loads(last)
        return obj["hash"], int(obj["seq"])

    def append(self, kind: str, **fields: Any) -> dict[str, Any]:
        with self._lock, self._filelock:
            prev, seq = self._tail()
            entry = {"seq": seq + 1, "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "kind": kind, **fields,
                     "prev": prev}
            entry["hash"] = entry_hash(prev, entry)
            line = json.dumps(entry, ensure_ascii=False, default=str) + "\n"
            self._fh.seek(0, os.SEEK_END)
            self._fh.write(line.encode("utf-8"))
            self._fh.flush()
            os.fsync(self._fh.fileno())
            self._prev = entry["hash"]
            return entry

    def close(self) -> None:
        self._fh.close()
        self._filelock.fh.close()


def read_entries(path: str | Path) -> Iterator[dict[str, Any]]:
    with Path(path).open("rb") as fh:
        for raw in fh:
            if raw.strip():
                yield json.loads(raw)


def verify(path: str | Path) -> tuple[bool, int, str]:
    """Walk the chain. Returns (ok, entries checked, message)."""
    prev = GENESIS
    n = 0
    try:
        with Path(path).open("rb") as fh:
            for lineno, raw in enumerate(fh, 1):
                if not raw.strip():
                    continue
                try:
                    entry = json.loads(raw)
                except json.JSONDecodeError:
                    return False, n, f"line {lineno}: not valid JSON"
                if entry.get("prev") != prev:
                    return False, n, f"line {lineno} (seq {entry.get('seq')}): does not follow the line before it"
                if entry_hash(prev, entry) != entry.get("hash"):
                    return False, n, f"line {lineno} (seq {entry.get('seq')}): content was changed"
                prev = entry["hash"]
                n += 1
    except FileNotFoundError:
        return False, 0, f"{path} does not exist"
    return True, n, f"{n} entries, chain intact, head {prev[:16]}"


def recent_call_times(path: str | Path, horizon: float = 3600.0) -> dict[str, list[float]]:
    """Calls forwarded in the last hour, per tool, so rate limits survive a restart of the proxy."""
    out: dict[str, list[float]] = {}
    p = Path(path)
    if not p.exists():
        return out
    now = time.time()
    for e in read_entries(p):
        if e.get("kind") == "forward" and isinstance(e.get("wall"), (int, float)) and now - e["wall"] <= horizon:
            out.setdefault(e["tool"], []).append(e["wall"])
    return out
