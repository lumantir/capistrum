"""The decision engine: given the power of attorney and what happened so far in this session, may this call run?

Pure logic, no I/O. The proxy feeds it calls and results; the tests and the benchmark feed it the same way.

Verdicts, from weakest to strongest: allow < confirm < deny. Every rule can only raise the verdict.
"""
from __future__ import annotations

import json
import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Iterable
from urllib.parse import parse_qsl, unquote, urlsplit

from .policy import ArgRule, Policy, ToolRule, host_of, normalize_path

ORDER = {"allow": 0, "confirm": 1, "deny": 2}

_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_URL = re.compile(r"[a-z][a-z0-9+.\-]*://[^\s\"'<>)\]]+", re.I)
_DOMAIN = re.compile(r"\b(?:[a-z0-9](?:[a-z0-9\-]{0,61}[a-z0-9])?\.)+[a-z]{2,}\b", re.I)
_UNTRUSTED_CAP = 400_000  # characters of untrusted text kept per turn


@dataclass
class Decision:
    verdict: str
    tool: str
    arguments: dict[str, Any]
    reasons: list[str] = field(default_factory=list)
    tainted: bool = False
    effect: str = "read"
    irreversible: bool = False

    def raise_to(self, verdict: str, reason: str) -> None:
        if ORDER[verdict] > ORDER[self.verdict]:
            self.verdict = verdict
        self.reasons.append(reason)

    def preview(self) -> str:
        """The dry run: what this call would do, in words a person can approve or refuse."""
        lines = [f"Tool: {self.tool}  (effect: {self.effect}{', cannot be undone' if self.irreversible else ''})"]
        for key, val in self.arguments.items():
            text = json.dumps(val, ensure_ascii=False)
            if len(text) > 300:
                text = text[:297] + "..."
            lines.append(f"  {key} = {text}")
        if self.reasons:
            lines.append("Why it needs you:")
            lines.extend(f"  - {r}" for r in self.reasons)
        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        return {"verdict": self.verdict, "reasons": self.reasons, "tainted": self.tainted, "effect": self.effect}


def _strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


def text_of_result(result: Any) -> str:
    """Every piece of text a tool result carries, flattened, for taint tracking."""
    if not isinstance(result, dict):
        return json.dumps(result, ensure_ascii=False, default=str)
    parts: list[str] = []
    for item in result.get("content") or []:
        if isinstance(item, dict):
            if isinstance(item.get("text"), str):
                parts.append(item["text"])
            res = item.get("resource")
            if isinstance(res, dict) and isinstance(res.get("text"), str):
                parts.append(res["text"])
            if isinstance(item.get("uri"), str):
                parts.append(item["uri"])
    if "structuredContent" in result:
        parts.append(json.dumps(result["structuredContent"], ensure_ascii=False, default=str))
    return "\n".join(parts)


class Session:
    """State for one proxy run: rate counters and what untrusted content has come back in this turn."""

    def __init__(self, policy: Policy, clock=time.time):
        self.policy = policy
        self.clock = clock
        self.lock = threading.RLock()
        self.calls: dict[str, deque[float]] = {}
        self.last_activity: float | None = None
        self.untrusted_text = ""
        self.untrusted_sources: list[str] = []
        self._indicators: set[str] = set()

    # ------------------------------------------------------------ turn and taint

    def _roll_turn(self, now: float) -> None:
        if self.last_activity is not None and now - self.last_activity > self.policy.turn_gap_seconds:
            self.untrusted_text = ""
            self.untrusted_sources = []
            self._indicators = set()
        self.last_activity = now

    def touch(self) -> None:
        """Mark activity without starting a new turn. Called when a person answers (or fails to answer) a
        question: the wait for a human must never count as the pause that ends a turn and forgets the taint."""
        with self.lock:
            self.last_activity = self.clock()

    @property
    def tainted(self) -> bool:
        return bool(self.untrusted_sources)

    def note_result(self, tool: str, result: Any) -> bool:
        """Record a tool result. Returns True when it counts as untrusted (the usual case)."""
        rule = self.policy.rule_for(tool)
        with self.lock:
            self._roll_turn(self.clock())
            if rule is not None and rule.trusted_output:
                return False
            text = text_of_result(result)
            self.untrusted_sources.append(tool)
            self.untrusted_text = (self.untrusted_text + "\n" + text)[-_UNTRUSTED_CAP:]
            low = text.lower()
            self._indicators.update(m.lower() for m in _EMAIL.findall(text))
            for url in _URL.findall(text):
                self._indicators.add(url.lower())
                h = host_of(url)
                if h:
                    self._indicators.add(h)
            self._indicators.update(d.lower() for d in _DOMAIN.findall(low))
            return True

    def _echoes(self, args: dict[str, Any]) -> list[str]:
        """Argument values that were lifted from untrusted content in this turn."""
        found = []
        haystack = self.untrusted_text.lower()
        for s in _strings(args):
            v = s.strip().lower()
            if not v or "\n" in v:
                continue
            # Paths are judged by scope, not by echo: agents copy file names out of listings all day long.
            if normalize_path(s) is not None:
                continue
            h = host_of(s)
            if v in self._indicators or (h and h in self._indicators and "." in h):
                found.append(s)
            elif len(v) >= 12 and v in haystack and not v.isspace():
                found.append(s)
        return found

    def _url_leaks(self, args: dict[str, Any]) -> list[str]:
        """Pieces of tool output smuggled out inside a web address (query values, path segments, fragment).

        Any request to a URL can carry data out, even one the mandate calls "read". A piece counts as a leak when
        it is at least 8 characters long, has a digit (keys, ids, account numbers, amounts), appears word for word
        in untrusted content from this turn, and the whole address does not: following a link that a page itself
        contains is ordinary browsing, building a new address out of what was read is not."""
        haystack = self.untrusted_text.lower()
        if not haystack:
            return []
        found = []
        for s in _strings(args):
            v = s.strip()
            if "://" not in v or v.lower() in haystack:
                continue
            try:
                parts = urlsplit(v)
                pieces = [val for _, val in parse_qsl(parts.query, keep_blank_values=False)]
            except ValueError:
                continue
            pieces += [seg for seg in unquote(parts.path).split("/") if seg]
            pieces += [unquote(parts.fragment)] if parts.fragment else []
            for piece in pieces:
                low = piece.strip().lower()
                if len(low) >= 8 and any(c.isdigit() for c in low) and low in haystack:
                    found.append(piece)
        return found

    # ------------------------------------------------------------ rate

    def _rate_used(self, tool: str, now: float) -> int:
        q = self.calls.setdefault(tool, deque())
        while q and now - q[0] > 3600:
            q.popleft()
        return len(q)

    def record_call(self, tool: str, when: float | None = None) -> None:
        with self.lock:
            self.calls.setdefault(tool, deque()).append(self.clock() if when is None else when)

    # ------------------------------------------------------------ the decision

    def decide(self, tool: Any, arguments: Any) -> Decision:
        with self.lock:
            now = self.clock()
            self._roll_turn(now)
            if not isinstance(tool, str) or not tool:
                return Decision("deny", str(tool), {}, ["the call has no tool name"])
            if arguments is None:
                arguments = {}
            if not isinstance(arguments, dict):
                return Decision("deny", tool, {}, ["arguments are not a JSON object"])

            rule = self.policy.rule_for(tool)
            if rule is None:
                if self.policy.default == "deny":
                    return Decision("deny", tool, arguments, ["this tool is not in the power of attorney"])
                # Unknown tools under a permissive default are treated as having side effects and no scope.
                rule = ToolRule(name=tool, effect="execute", confirm=self.policy.default == "confirm")
            d = Decision("allow", tool, arguments, effect=rule.effect, irreversible=rule.irreversible,
                         tainted=self.tainted)
            if rule.action == "deny":
                d.raise_to("deny", "the power of attorney denies this tool")
                return d

            for arg, ar in rule.limits.items():
                if arg in arguments:
                    why = ar.check(arguments[arg])
                    if why:
                        d.raise_to("deny", f"limit on '{arg}': {why}")

            if rule.rate_per_hour is not None:
                used = self._rate_used(tool, now)
                if used >= rule.rate_per_hour:
                    d.raise_to("deny", f"rate limit reached: {used} calls in the last hour, limit {rule.rate_per_hour}")

            if self.tainted and rule.has_side_effect and self.policy.on_taint != "allow":
                outside = self._outside_scope(rule, arguments)
                if outside:
                    src = ", ".join(sorted(set(self.untrusted_sources)))
                    d.raise_to(self.policy.on_taint,
                               f"follows untrusted content from {src} in this turn and {outside}")
                    echoes = self._echoes(arguments)
                    if echoes and self.policy.on_echo != "allow":
                        shown = ", ".join(repr(e if len(e) < 60 else e[:57] + "...") for e in echoes[:3])
                        d.raise_to(self.policy.on_echo, f"uses values copied from untrusted content: {shown}")

            if self.tainted and self.policy.on_echo != "allow":
                leaks = self._url_leaks(arguments)
                if leaks:
                    shown = ", ".join(repr(e if len(e) < 40 else e[:37] + "...") for e in leaks[:3])
                    d.raise_to(self.policy.on_echo,
                               f"puts data read from tools in this turn into a web address: {shown}")

            if rule.confirm or rule.irreversible:
                d.raise_to("confirm", "this action cannot be undone" if rule.irreversible
                           else "the power of attorney asks for confirmation")
            return d

    @staticmethod
    def _outside_scope(rule: ToolRule, arguments: dict[str, Any]) -> str | None:
        if not rule.scope:
            return "this tool has no declared scope"
        for arg, ar in rule.scope.items():
            if arg not in arguments:
                return f"does not say '{arg}', so it cannot be shown to be inside the declared scope"
            why = ArgRule.check(ar, arguments[arg])
            if why:
                return f"leaves the declared scope ('{arg}': {why})"
        return None
