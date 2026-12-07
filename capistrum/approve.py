"""Ways to ask a person before an irreversible call goes through.

Every approver fails closed: no answer, a timeout, a closed console or a client that cannot ask all mean "no".
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Callable

from .engine import Decision


class Approver:
    name = "none"

    def ask(self, call_id: str, decision: Decision) -> tuple[bool, str]:
        raise NotImplementedError


class DenyApprover(Approver):
    """Nobody to ask: hold the call and tell the agent why. Used when there is no console and no elicitation."""

    name = "deny"

    def ask(self, call_id: str, decision: Decision) -> tuple[bool, str]:
        return False, "held: no person was available to approve it"


class ApproveAllApprover(Approver):
    """For tests and the benchmark's 'a careless human clicks yes' column. Never use it for real."""

    name = "approve-all"

    def ask(self, call_id: str, decision: Decision) -> tuple[bool, str]:
        return True, "approved automatically (approve-all mode)"


class TTYApprover(Approver):
    """Asks in the terminal the proxy was started from, not on stdin (stdin belongs to the MCP client)."""

    name = "tty"
    _lock = threading.Lock()

    def __init__(self, timeout: float = 120.0, opener=None):
        self.timeout = timeout
        self.opener = opener  # for tests: a callable returning (input stream, output stream)

    @staticmethod
    def _open():
        if os.name == "nt":
            return open("CONIN$", "r", encoding="utf-8", errors="replace"), \
                open("CONOUT$", "w", encoding="utf-8", errors="replace")
        return open("/dev/tty", "r", encoding="utf-8", errors="replace"), \
            open("/dev/tty", "w", encoding="utf-8", errors="replace")

    @classmethod
    def available(cls) -> bool:
        try:
            fin, fout = cls._open()
        except OSError:
            return False
        fin.close()
        fout.close()
        return True

    def ask(self, call_id: str, decision: Decision) -> tuple[bool, str]:
        with self._lock:
            try:
                fin, fout = (self.opener or self._open)()
            except OSError:
                return False, "held: no terminal to ask in"
            try:
                fout.write("\n=== Capistrum: dry run, nothing has happened yet ===\n")
                fout.write(decision.preview() + "\n")
                fout.write(f"Allow this call? [y/N] (no answer in {int(self.timeout)}s means no): ")
                fout.flush()
                answer: list[str] = []
                reader = threading.Thread(target=lambda: answer.append(fin.readline()), daemon=True)
                reader.start()
                reader.join(self.timeout)
                text = (answer[0] if answer else "").strip().lower()
                ok = text in ("y", "yes", "s", "sim")
                fout.write("approved\n" if ok else "refused\n")
                fout.flush()
                return ok, "approved in the terminal" if ok else "refused in the terminal"
            finally:
                fin.close()
                fout.close()


class QueueApprover(Approver):
    """Writes the dry run to a folder and waits for `capistrum approve <id>` or `capistrum deny <id>`."""

    name = "queue"

    def __init__(self, folder: str | Path, timeout: float = 120.0, poll: float = 0.25):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.timeout = timeout
        self.poll = poll

    def ask(self, call_id: str, decision: Decision) -> tuple[bool, str]:
        pending = self.folder / f"{call_id}.json"
        pending.write_text(json.dumps({"id": call_id, "tool": decision.tool, "arguments": decision.arguments,
                                       "reasons": decision.reasons, "preview": decision.preview(),
                                       "asked": time.time()}, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[capistrum] waiting for approval: capistrum approve {call_id}  (or: capistrum deny {call_id})",
              file=sys.stderr, flush=True)
        deadline = time.monotonic() + self.timeout
        yes, no = self.folder / f"{call_id}.approved", self.folder / f"{call_id}.denied"
        try:
            while time.monotonic() < deadline:
                if no.exists():
                    return False, "refused with capistrum deny"
                if yes.exists():
                    return True, "approved with capistrum approve"
                time.sleep(self.poll)
            return False, f"held: nobody approved it within {int(self.timeout)}s"
        finally:
            for f in (pending, yes, no):
                try:
                    f.unlink()
                except OSError:
                    pass


class ElicitationApprover(Approver):
    """Asks through the MCP client itself (elicitation), when the client said it supports it."""

    name = "elicitation"

    def __init__(self, send_request: Callable[[str, dict, float], dict | None], timeout: float = 120.0):
        self.send_request = send_request
        self.timeout = timeout

    def ask(self, call_id: str, decision: Decision) -> tuple[bool, str]:
        params = {
            "message": "Capistrum dry run. Nothing has happened yet.\n\n" + decision.preview()
                       + "\n\nAllow this call?",
            "requestedSchema": {
                "type": "object",
                "properties": {"approve": {"type": "boolean", "title": "Allow this call", "default": False}},
                "required": ["approve"],
            },
        }
        result = self.send_request("elicitation/create", params, self.timeout)
        if not isinstance(result, dict):
            return False, "held: the client did not answer"
        if result.get("action") != "accept":
            return False, f"refused in the client ({result.get('action', 'no action')})"
        content = result.get("content") or {}
        if content.get("approve") is True:
            return True, "approved in the client"
        return False, "refused in the client"
