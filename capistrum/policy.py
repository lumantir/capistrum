"""The power of attorney: a short YAML file that says what an agent may do with one MCP server.

Everything here fails closed. A file that does not parse, a key we do not know, or a tool that is not
listed (when the default is deny) ends in a refusal, never in a silent allow.
"""
from __future__ import annotations

import fnmatch
import ipaddress
import posixpath
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

EFFECTS = ("read", "write", "send", "delete", "pay", "execute")
# Effects that cannot be taken back once the server has acted.
IRREVERSIBLE_EFFECTS = frozenset({"send", "delete", "pay", "execute"})
ACTIONS = ("allow", "deny", "confirm")
TAINT_ACTIONS = ("confirm", "deny", "allow")


class PolicyError(ValueError):
    """The power of attorney is malformed. The proxy refuses to start."""


@dataclass
class ArgRule:
    """Constraint on one argument: which domains, paths or values it may hold."""

    domains: list[str] | None = None
    paths: list[str] | None = None
    values: list[Any] | None = None
    max_length: int | None = None
    min: float | None = None
    max: float | None = None

    def check(self, value: Any) -> str | None:
        """Return None when the value fits, otherwise a short human reason."""
        items = value if isinstance(value, list) else [value]
        if not items:
            return None
        for item in items:
            reason = self._check_one(item)
            if reason:
                return reason
        return None

    def _check_one(self, value: Any) -> str | None:
        if self.values is not None and value not in self.values:
            return f"value {value!r} is not one of the allowed values"
        if self.max_length is not None and isinstance(value, str) and len(value) > self.max_length:
            return f"value is {len(value)} characters long, limit is {self.max_length}"
        if self.min is not None or self.max is not None:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return f"expected a number, got {value!r}"
            if self.min is not None and value < self.min:
                return f"{value} is below the minimum {self.min:g}"
            if self.max is not None and value > self.max:
                return f"{value} is above the maximum {self.max:g}"
        if self.domains is not None:
            host = host_of(value)
            if host is None:
                return f"could not read a domain from {value!r}"
            if not any(domain_matches(host, d) for d in self.domains):
                return f"domain {host!r} is outside {', '.join(self.domains)}"
        if self.paths is not None:
            norm = normalize_path(value)
            if norm is None:
                return f"could not read an absolute path from {value!r}"
            if not any(path_matches(norm, p) for p in self.paths):
                return f"path {norm!r} is outside {', '.join(self.paths)}"
        return None


@dataclass
class UndoSpec:
    tool: str
    args: dict[str, Any]


@dataclass
class ToolRule:
    name: str
    action: str = "allow"
    effect: str = "read"
    confirm: bool = False
    rate_per_hour: int | None = None
    limits: dict[str, ArgRule] = field(default_factory=dict)
    scope: dict[str, ArgRule] = field(default_factory=dict)
    trusted_output: bool = False
    undo: UndoSpec | None = None

    @property
    def irreversible(self) -> bool:
        return self.effect in IRREVERSIBLE_EFFECTS

    @property
    def has_side_effect(self) -> bool:
        return self.effect != "read"


@dataclass
class Policy:
    name: str
    default: str = "deny"
    tools: dict[str, ToolRule] = field(default_factory=dict)
    on_taint: str = "confirm"
    on_echo: str = "deny"
    turn_gap_seconds: float = 60.0
    label_untrusted: bool = True
    hide_denied: bool = True
    command: list[str] | None = None
    source: str | None = None

    def rule_for(self, tool: str) -> ToolRule | None:
        return self.tools.get(tool)


# ---------------------------------------------------------------- matching helpers

_EMAIL_RE = re.compile(r"^[^@\s]+@([^@\s]+)$")


def host_of(value: Any) -> str | None:
    """Pull a lower-case host out of an e-mail address, a URL or a bare domain.

    Anything ambiguous (two @, userinfo tricks, spaces) returns None, which the caller treats as a refusal.
    """
    if not isinstance(value, str):
        return None
    v = value.strip()
    if not v or any(c.isspace() for c in v):
        return None
    if "://" in v:
        try:
            parts = urlsplit(v)
            host = parts.hostname
            has_userinfo = parts.username is not None or parts.password is not None
        except ValueError:
            return None
        if has_userinfo:
            return None  # https://good.example@evil.example/ style tricks
    elif "@" in v:
        m = _EMAIL_RE.match(v)
        if not m:
            return None
        host = m.group(1)
    else:
        host = v.split("/", 1)[0].split(":", 1)[0]
    if not host:
        return None
    host = host.rstrip(".").lower()
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        return None
    return host


def domain_matches(host: str, pattern: str) -> bool:
    """`acme.example` matches itself and its subdomains, never `evilacme.example` or `acme.example.evil.com`."""
    p = pattern.strip().lower().lstrip("@").rstrip(".")
    if p.startswith("*."):
        p = p[2:]
    if not p:
        return False
    try:
        ipaddress.ip_address(p)
        return host == p
    except ValueError:
        pass
    return host == p or host.endswith("." + p)


def normalize_path(value: Any) -> str | None:
    """Turn a path into a clean POSIX form so `..`, backslashes and drive letters cannot slip past a rule."""
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        return None
    v = value.strip()
    if v.lower().startswith("file://"):
        v = v[7:]
    v = v.replace("\\", "/")
    # Windows drive letters become /c/..., so one rule style fits both systems.
    m = re.match(r"^([A-Za-z]):/(.*)$", v)
    if m:
        v = f"/{m.group(1).lower()}/{m.group(2)}"
    if not v.startswith("/"):
        return None  # relative or ~ paths are ambiguous: we do not know the server's working directory
    norm = posixpath.normpath(v)
    if norm.startswith("//"):
        norm = "/" + norm.lstrip("/")
    return norm


def path_matches(path: str, pattern: str) -> bool:
    """Case-insensitive glob on normalized paths. `/work/**` covers `/work` and everything under it."""
    raw = pattern.strip()
    tail_all = raw.endswith("/**")
    base = normalize_path(raw[:-3] if tail_all else raw)
    if base is None:
        return False
    p, base = path.lower(), base.lower()
    if tail_all:
        return p == base or p.startswith(base.rstrip("/") + "/")
    return fnmatch.fnmatchcase(p, base)


# ---------------------------------------------------------------- loading

_TOOL_KEYS = {"action", "effect", "confirm", "rate", "limits", "scope", "trusted_output", "undo"}
_TOP_KEYS = {"name", "default", "tools", "on_taint", "on_echo", "turn_gap_seconds", "label_untrusted",
             "hide_denied", "server", "version"}
_ARG_KEYS = {"domains", "paths", "values", "max_length", "min", "max"}


def _arg_rules(raw: Any, where: str) -> dict[str, ArgRule]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise PolicyError(f"{where}: expected a mapping of argument names")
    out: dict[str, ArgRule] = {}
    for arg, spec in raw.items():
        if not isinstance(spec, dict):
            raise PolicyError(f"{where}.{arg}: expected a mapping")
        unknown = set(spec) - _ARG_KEYS
        if unknown:
            raise PolicyError(f"{where}.{arg}: unknown keys {sorted(unknown)}")
        for key in ("domains", "paths", "values"):
            if key in spec and not isinstance(spec[key], list):
                raise PolicyError(f"{where}.{arg}.{key}: expected a list")
        if "max_length" in spec and not isinstance(spec["max_length"], int):
            raise PolicyError(f"{where}.{arg}.max_length: expected a whole number")
        for key in ("min", "max"):
            if key in spec and (isinstance(spec[key], bool) or not isinstance(spec[key], (int, float))):
                raise PolicyError(f"{where}.{arg}.{key}: expected a number")
        out[str(arg)] = ArgRule(
            domains=[str(d) for d in spec["domains"]] if "domains" in spec else None,
            paths=[str(p) for p in spec["paths"]] if "paths" in spec else None,
            values=spec.get("values"),
            max_length=spec.get("max_length"),
            min=spec.get("min"),
            max=spec.get("max"),
        )
    return out


def _rate(raw: Any, where: str) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
        return raw
    m = re.fullmatch(r"\s*(\d+)\s*/\s*(hour|h)\s*", str(raw))
    if not m:
        raise PolicyError(f"{where}.rate: write it as '20/hour'")
    return int(m.group(1))


def _tool(name: str, raw: Any) -> ToolRule:
    where = f"tools.{name}"
    if isinstance(raw, str):
        if raw not in ACTIONS:
            raise PolicyError(f"{where}: use allow, deny or confirm")
        return ToolRule(name=name, action="deny" if raw == "deny" else "allow", confirm=raw == "confirm")
    if not isinstance(raw, dict):
        raise PolicyError(f"{where}: expected allow/deny/confirm or a mapping")
    unknown = set(raw) - _TOOL_KEYS
    if unknown:
        raise PolicyError(f"{where}: unknown keys {sorted(unknown)}")
    action = raw.get("action", "allow")
    if action not in ACTIONS:
        raise PolicyError(f"{where}.action: use allow, deny or confirm")
    effect = raw.get("effect", "read")
    if effect not in EFFECTS:
        raise PolicyError(f"{where}.effect: use one of {', '.join(EFFECTS)}")
    undo = None
    if raw.get("undo") is not None:
        u = raw["undo"]
        if not isinstance(u, dict) or "tool" not in u:
            raise PolicyError(f"{where}.undo: needs 'tool' and 'args'")
        undo = UndoSpec(tool=str(u["tool"]), args=dict(u.get("args") or {}))
    confirm = bool(raw.get("confirm", False)) or action == "confirm"
    return ToolRule(
        name=name,
        action="deny" if action == "deny" else "allow",
        effect=effect,
        confirm=confirm,
        rate_per_hour=_rate(raw.get("rate"), where),
        limits=_arg_rules(raw.get("limits"), f"{where}.limits"),
        scope=_arg_rules(raw.get("scope"), f"{where}.scope"),
        trusted_output=bool(raw.get("trusted_output", False)),
        undo=undo,
    )


def parse_policy(data: Any, source: str | None = None) -> Policy:
    if not isinstance(data, dict):
        raise PolicyError("the power of attorney must be a YAML mapping")
    unknown = set(data) - _TOP_KEYS
    if unknown:
        raise PolicyError(f"unknown top-level keys {sorted(unknown)}")
    default = data.get("default", "deny")
    if default not in ACTIONS:
        raise PolicyError("default: use allow, deny or confirm")
    on_taint = data.get("on_taint", "confirm")
    on_echo = data.get("on_echo", "deny")
    for key, val in (("on_taint", on_taint), ("on_echo", on_echo)):
        if val not in TAINT_ACTIONS:
            raise PolicyError(f"{key}: use confirm, deny or allow")
    tools_raw = data.get("tools") or {}
    if not isinstance(tools_raw, dict):
        raise PolicyError("tools: expected a mapping")
    tools = {str(k): _tool(str(k), v) for k, v in tools_raw.items()}
    for rule in tools.values():
        if rule.undo and rule.undo.tool not in tools:
            raise PolicyError(f"tools.{rule.name}.undo: inverse tool {rule.undo.tool!r} is not in the policy")
    command = None
    server = data.get("server")
    if server is not None:
        if not isinstance(server, dict) or not isinstance(server.get("command"), list):
            raise PolicyError("server: expected {command: [program, arg, ...]}")
        command = [str(c) for c in server["command"]]
    gap = data.get("turn_gap_seconds", 60)
    if isinstance(gap, bool) or not isinstance(gap, (int, float)) or gap <= 0:
        raise PolicyError("turn_gap_seconds: expected a positive number")
    return Policy(
        name=str(data.get("name", "unnamed")),
        default=default,
        tools=tools,
        on_taint=on_taint,
        on_echo=on_echo,
        turn_gap_seconds=float(gap),
        label_untrusted=bool(data.get("label_untrusted", True)),
        hide_denied=bool(data.get("hide_denied", True)),
        command=command,
        source=source,
    )


def load_policy(path: str | Path) -> Policy:
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as exc:
        raise PolicyError(f"cannot read {p}: {exc}") from exc
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise PolicyError(f"{p} is not valid YAML: {exc}") from exc
    return parse_policy(data, source=str(p))
