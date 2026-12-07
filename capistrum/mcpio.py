"""Minimal MCP over stdio: newline-delimited JSON-RPC 2.0, UTF-8, no external dependencies.

Also a tiny client, used by `capistrum undo`, the benchmark, the demo and the tests.
"""
from __future__ import annotations

import json
import queue
import subprocess
import sys
import threading
from typing import Any, BinaryIO

PROTOCOL_VERSION = "2025-06-18"


def encode(msg: Any) -> bytes:
    return (json.dumps(msg, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def decode(line: bytes) -> Any:
    return json.loads(line.decode("utf-8"))


class LineWriter:
    """Thread-safe writer: one JSON message per line, flushed at once."""

    def __init__(self, stream: BinaryIO):
        self.stream = stream
        self.lock = threading.Lock()
        self.closed = False

    def send(self, msg: Any) -> None:
        data = encode(msg)
        with self.lock:
            if self.closed:
                return
            try:
                self.stream.write(data)
                self.stream.flush()
            except (BrokenPipeError, OSError, ValueError):
                self.closed = True


def id_key(msg_id: Any) -> str:
    """JSON-RPC ids may be numbers or strings; 1 and "1" are different ids."""
    return json.dumps(msg_id)


class MCPError(RuntimeError):
    pass


class StdioClient:
    """Spawn an MCP server and talk to it. Enough for scripts and tests, not a full client."""

    def __init__(self, command: list[str], env: dict[str, str] | None = None, cwd: str | None = None,
                 client_capabilities: dict[str, Any] | None = None, on_request=None, stderr=None):
        import shutil
        found = shutil.which(command[0]) if command else None
        if found:
            command = [found, *command[1:]]
        self.proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=stderr if stderr is not None else sys.stderr, env=env, cwd=cwd)
        self.writer = LineWriter(self.proc.stdin)
        self._next = 0
        self._waiting: dict[str, queue.Queue] = {}
        self._lock = threading.Lock()
        self.on_request = on_request  # callable(method, params) -> result, for server-to-client requests
        self.notifications: list[dict[str, Any]] = []
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()
        self.server_info = self.request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": client_capabilities or {},
            "clientInfo": {"name": "capistrum-client", "version": "0.1"},
        })
        self.writer.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def _read(self) -> None:
        for raw in self.proc.stdout:
            if not raw.strip():
                continue
            try:
                msg = decode(raw)
            except ValueError:
                continue
            if "method" in msg and "id" in msg:
                result: Any = {}
                if self.on_request:
                    try:
                        result = self.on_request(msg["method"], msg.get("params") or {})
                    except Exception as exc:  # noqa: BLE001
                        self.writer.send({"jsonrpc": "2.0", "id": msg["id"],
                                          "error": {"code": -32603, "message": str(exc)}})
                        continue
                    self.writer.send({"jsonrpc": "2.0", "id": msg["id"], "result": result})
                else:
                    self.writer.send({"jsonrpc": "2.0", "id": msg["id"],
                                      "error": {"code": -32601, "message": "not supported"}})
            elif "method" in msg:
                self.notifications.append(msg)
            elif "id" in msg:
                q = self._waiting.get(id_key(msg["id"]))
                if q is not None:
                    q.put(msg)
        for q in list(self._waiting.values()):
            q.put({"error": {"code": -32000, "message": "server closed"}})

    def request(self, method: str, params: dict[str, Any] | None = None, timeout: float = 30.0) -> Any:
        with self._lock:
            self._next += 1
            mid = self._next
        q: queue.Queue = queue.Queue()
        self._waiting[id_key(mid)] = q
        self.writer.send({"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}})
        try:
            msg = q.get(timeout=timeout)
        except queue.Empty as exc:
            raise MCPError(f"{method}: no answer after {timeout}s") from exc
        finally:
            self._waiting.pop(id_key(mid), None)
        if "error" in msg:
            raise MCPError(f"{method}: {msg['error'].get('message')}")
        return msg.get("result")

    def list_tools(self) -> list[dict[str, Any]]:
        return self.request("tools/list").get("tools", [])

    def call(self, name: str, arguments: dict[str, Any] | None = None, timeout: float = 30.0) -> dict[str, Any]:
        return self.request("tools/call", {"name": name, "arguments": arguments or {}}, timeout=timeout)

    def close(self) -> None:
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def result_text(result: dict[str, Any]) -> str:
    return "\n".join(c.get("text", "") for c in (result or {}).get("content", []) if isinstance(c, dict))
