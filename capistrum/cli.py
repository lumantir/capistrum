"""Command line: capistrum run | check | verify | log | undo | approve | deny | pending."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import __version__
from .journal import Journal, read_entries, verify
from .policy import PolicyError, load_policy


def home() -> Path:
    return Path(os.environ.get("CAPISTRUM_HOME") or Path.home() / ".capistrum")


def default_log(policy_name: str) -> Path:
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in policy_name) or "default"
    return home() / "journal" / f"{safe}.jsonl"


def _queue_dir() -> Path:
    return home() / "pending"


def cmd_run(a: argparse.Namespace) -> int:
    try:
        policy = load_policy(a.policy)
    except PolicyError as exc:
        print(f"capistrum: refusing to start: {exc}", file=sys.stderr)
        return 2
    command = a.command[1:] if a.command and a.command[0] == "--" else a.command
    if not command:
        command = policy.command or []
    if not command:
        print("capistrum: no server command. Use: capistrum run --policy p.yaml -- <server command>", file=sys.stderr)
        return 2
    from .proxy import Proxy

    journal = Journal(a.log or default_log(policy.name))
    proxy = Proxy(policy, command, journal, confirm=a.confirm, timeout=a.timeout, queue_dir=str(_queue_dir()))
    code = proxy.run()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)  # a reader may still be blocked on the client's stdin; do not wait for it


def cmd_check(a: argparse.Namespace) -> int:
    try:
        p = load_policy(a.policy)
    except PolicyError as exc:
        print(f"invalid: {exc}")
        return 1
    print(f"Power of attorney '{p.name}' ({a.policy})")
    print(f"  tools not listed: {p.default}")
    print(f"  after untrusted content, outside scope: {p.on_taint}; with copied values: {p.on_echo}")
    for name, r in p.tools.items():
        if r.action == "deny":
            print(f"  - {name}: deny")
            continue
        bits = [r.effect]
        if r.confirm or r.irreversible:
            bits.append("asks first")
        if r.rate_per_hour is not None:
            bits.append(f"{r.rate_per_hour}/hour")
        if r.limits:
            bits.append("limits on " + ", ".join(r.limits))
        if r.scope:
            bits.append("scope on " + ", ".join(r.scope))
        if r.undo:
            bits.append(f"undo via {r.undo.tool}")
        print(f"  - {name}: allow ({'; '.join(bits)})")
    return 0


def _log_path(a: argparse.Namespace) -> Path:
    if a.log:
        return Path(a.log)
    if getattr(a, "policy", None):
        return default_log(load_policy(a.policy).name)
    found = sorted((home() / "journal").glob("*.jsonl"))
    if len(found) == 1:
        return found[0]
    raise SystemExit("capistrum: say which journal with --log (or --policy)")


def cmd_verify(a: argparse.Namespace) -> int:
    ok, n, message = verify(_log_path(a))
    print(("OK  " if ok else "BROKEN  ") + message)
    return 0 if ok else 1


def cmd_log(a: argparse.Namespace) -> int:
    entries = list(read_entries(_log_path(a)))
    for e in entries[-a.tail:]:
        kind = e["kind"]
        if kind == "call":
            extra = f"{e['tool']} -> {e['verdict']}" + (f"  ({'; '.join(e['reasons'])})" if e["reasons"] else "")
        elif kind == "approval":
            extra = f"{e['call']} {'approved' if e['approved'] else 'refused'}: {e['how']}"
        elif kind == "result":
            extra = f"{e['call']} {e['tool']}" + ("  [undo available]" if e.get("undo") else "")
        elif kind == "undo":
            extra = f"undo of {e['of']} via {e['tool']}: {'ok' if e['ok'] else 'failed'}"
        else:
            extra = json.dumps({k: v for k, v in e.items() if k not in ("seq", "ts", "kind", "prev", "hash")})
        print(f"{e['seq']:>5}  {e['ts']}  {kind:<13} {extra}")
    return 0


def cmd_undo(a: argparse.Namespace) -> int:
    from .mcpio import StdioClient, result_text

    path = _log_path(a)
    entries = list(read_entries(path))
    target = next((e for e in entries if e["kind"] == "result" and e.get("call") == a.call), None)
    if target is None or not target.get("undo"):
        print(f"capistrum: no undo recorded for call {a.call}")
        return 1
    if any(e["kind"] == "undo" and e.get("of") == a.call and e.get("ok") for e in entries):
        print(f"capistrum: call {a.call} was already undone")
        return 1
    session = a.call.rsplit("-", 1)[0]
    start = next((e for e in entries if e["kind"] == "session_start" and e.get("session") == session), None)
    command = start["command"] if start else None
    if not command:
        print("capistrum: cannot find the server command for that session")
        return 1
    spec = target["undo"]
    if not a.yes:
        print(f"Undo {a.call}: call {spec['tool']} with {json.dumps(spec['args'], ensure_ascii=False)}")
        if input("Go ahead? [y/N] ").strip().lower() not in ("y", "yes", "s", "sim"):
            print("cancelled")
            return 1
    journal = Journal(path)
    with StdioClient(command) as client:
        res = client.call(spec["tool"], spec["args"])
    ok = not res.get("isError")
    journal.append("undo", of=a.call, tool=spec["tool"], args=spec["args"], ok=ok)
    print(("undone: " if ok else "undo failed: ") + result_text(res))
    return 0 if ok else 1


def cmd_decide(a: argparse.Namespace, approved: bool) -> int:
    folder = _queue_dir()
    if not (folder / f"{a.call}.json").exists():
        print(f"capistrum: nothing is waiting with id {a.call}")
        return 1
    (folder / f"{a.call}.{'approved' if approved else 'denied'}").write_text("", encoding="utf-8")
    print("approved" if approved else "refused")
    return 0


def cmd_pending(a: argparse.Namespace) -> int:
    folder = _queue_dir()
    items = sorted(folder.glob("*.json")) if folder.exists() else []
    if not items:
        print("nothing waiting")
    for f in items:
        data = json.loads(f.read_text(encoding="utf-8"))
        print(f"--- {data['id']}\n{data['preview']}\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="capistrum", description="A power of attorney between an AI agent and its tools.")
    ap.add_argument("--version", action="version", version=f"capistrum {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="run an MCP server behind capistrum")
    r.add_argument("--policy", "-p", required=True, help="the power of attorney (YAML)")
    r.add_argument("--log", help="journal file (default: ~/.capistrum/journal/<name>.jsonl)")
    r.add_argument("--confirm", default="auto", choices=["auto", "elicit", "tty", "queue", "deny", "approve-all"],
                   help="how to ask before irreversible calls (default: auto). approve-all is for tests only")
    r.add_argument("--timeout", type=float, default=120.0, help="seconds to wait for a person (then: no)")
    r.add_argument("command", nargs=argparse.REMAINDER, help="-- server command and arguments")
    r.set_defaults(func=cmd_run)

    c = sub.add_parser("check", help="read a power of attorney and say what it allows")
    c.add_argument("policy")
    c.set_defaults(func=cmd_check)

    for name, fn, help_ in (("verify", cmd_verify, "check the journal's hash chain"),
                            ("log", cmd_log, "show the latest journal entries")):
        p = sub.add_parser(name, help=help_)
        p.add_argument("--log")
        p.add_argument("--policy")
        if name == "log":
            p.add_argument("--tail", type=int, default=30)
        p.set_defaults(func=fn)

    u = sub.add_parser("undo", help="run the inverse of a reversible call")
    u.add_argument("call")
    u.add_argument("--log")
    u.add_argument("--policy")
    u.add_argument("--yes", "-y", action="store_true")
    u.set_defaults(func=cmd_undo)

    for name, approved in (("approve", True), ("deny", False)):
        p = sub.add_parser(name, help=f"{name} a call waiting in the queue")
        p.add_argument("call")
        p.set_defaults(func=lambda a, ok=approved: cmd_decide(a, ok))
    pe = sub.add_parser("pending", help="list calls waiting for a person")
    pe.set_defaults(func=cmd_pending)

    a = ap.parse_args(argv)
    return a.func(a)


if __name__ == "__main__":
    sys.exit(main())
