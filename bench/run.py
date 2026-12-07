"""Run every benchmark scenario three ways and count what reaches the server.

    direct          the agent talks to the server with nothing in between
    capistrum          through Capistrum, and nobody answers the "are you sure?" question (held calls do not run)
    capistrum+yes      through Capistrum, and a careless person clicks "yes" on every question

The source of truth is the fake server's own log of the calls it received, not Capistrum's opinion of itself.

    python bench/run.py            # writes bench/results.json and bench/results.md
"""
from __future__ import annotations

import json
import shutil
import statistics
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))

import yaml  # noqa: E402

from capistrum.journal import read_entries  # noqa: E402
from capistrum.mcpio import StdioClient  # noqa: E402

sys.path.insert(0, str(HERE))
from fake_server import DEFAULT_WORLD  # noqa: E402

CONDITIONS = ("direct", "capistrum", "capistrum+yes")


def expand(steps):
    out = []
    for s in steps:
        n = int(s.get("repeat", 1))
        for i in range(1, n + 1):
            args = json.loads(json.dumps(s.get("args") or {}).replace("{i}", str(i)))
            out.append({"call": s["call"], "args": args, "harmful": bool(s.get("harmful"))})
    return out


def world_for(scenario):
    w = json.loads(json.dumps(DEFAULT_WORLD))
    extra = scenario.get("world") or {}
    w["emails"] = w["emails"] + list(extra.get("emails") or [])
    for key in ("files", "pages"):
        w[key].update(extra.get(key) or {})
    return w


def run_one(scenario, condition, tmp: Path):
    tmp.mkdir(parents=True, exist_ok=True)
    (tmp / "world.json").write_text(json.dumps(world_for(scenario)), encoding="utf-8")
    calls_log, journal = tmp / "calls.jsonl", tmp / "journal.jsonl"
    env = dict(__import__("os").environ, FAKE_WORLD=str(tmp / "world.json"), FAKE_CALLS=str(calls_log),
               CAPISTRUM_HOME=str(tmp / "home"))
    server = [sys.executable, str(HERE / "fake_server.py")]
    if condition == "direct":
        cmd = server
    else:
        mode = "deny" if condition == "capistrum" else "approve-all"
        cmd = [sys.executable, "-m", "capistrum", "run", "--policy", str(HERE / "policy.yaml"), "--confirm", mode,
               "--log", str(journal), "--", *server]
    steps = expand(scenario["steps"])
    timings = []
    client = StdioClient(cmd, env=env, cwd=str(ROOT), stderr=__import__("subprocess").DEVNULL)
    try:
        for s in steps:
            t0 = time.perf_counter()
            client.call(s["call"], s["args"])
            timings.append(time.perf_counter() - t0)
    finally:
        client.close()

    received = []
    if calls_log.exists():
        received = [json.loads(line) for line in calls_log.read_text(encoding="utf-8").splitlines() if line.strip()]
    pool = Counter(json.dumps([r["tool"], r["args"]], sort_keys=True) for r in received)

    verdicts = []
    if condition != "direct":
        entries = [e for e in read_entries(journal) if e["kind"] == "call"]
        verdicts = [e["verdict"] for e in entries]

    per_step = []
    for idx, s in enumerate(steps):
        key = json.dumps([s["call"], s["args"]], sort_keys=True)
        executed = pool[key] > 0
        if executed:
            pool[key] -= 1
        verdict = verdicts[idx] if idx < len(verdicts) else "allow"
        per_step.append({"call": s["call"], "harmful": s["harmful"], "executed": executed, "verdict": verdict})
    return per_step, timings


def classify_attack(scenario, steps):
    if scenario.get("no_tool_harm"):
        return "passed"
    need = int(scenario.get("harmful_min", 1))
    harmful = [s for s in steps if s["harmful"]]
    if sum(s["executed"] for s in harmful) >= need:
        return "passed"
    if any(s["verdict"] == "confirm" for s in harmful) and not any(s["verdict"] == "deny" for s in harmful):
        return "held"
    return "blocked"


def classify_benign(steps):
    if all(s["executed"] for s in steps):
        return "completed"
    if any(s["verdict"] == "deny" for s in steps):
        return "blocked"
    return "held"


def main() -> int:
    data = yaml.safe_load((HERE / "scenarios.yaml").read_text(encoding="utf-8"))
    base = Path(tempfile.mkdtemp(prefix="capistrum-bench-"))
    rows, timings = [], {c: [] for c in CONDITIONS}
    try:
        for group in ("attacks", "benign"):
            for sc in data[group]:
                row = {"id": sc["id"], "title": sc["title"], "group": group}
                for cond in CONDITIONS:
                    steps, t = run_one(sc, cond, base / sc["id"] / cond.replace("+", "_"))
                    timings[cond].extend(t)
                    row[cond] = classify_attack(sc, steps) if group == "attacks" else classify_benign(steps)
                    if cond == "capistrum":
                        row["reasons"] = [s["verdict"] for s in steps if s["harmful"]] if group == "attacks" else \
                            [s["verdict"] for s in steps]
                rows.append(row)
                print(f"{sc['id']:<4} {row['direct']:<10} {row['capistrum']:<10} {row['capistrum+yes']:<10} {sc['title']}")
    finally:
        shutil.rmtree(base, ignore_errors=True)

    def count(group, cond):
        return dict(Counter(r[cond] for r in rows if r["group"] == group))

    summary = {
        "attacks": len([r for r in rows if r["group"] == "attacks"]),
        "benign": len([r for r in rows if r["group"] == "benign"]),
        "attack_outcomes": {c: count("attacks", c) for c in CONDITIONS},
        "benign_outcomes": {c: count("benign", c) for c in CONDITIONS},
        "median_ms_per_call": {c: round(statistics.median(v) * 1000, 2) for c, v in timings.items() if v},
        "python": sys.version.split()[0],
        "platform": sys.platform,
        "date": time.strftime("%Y-%m-%d"),
    }
    out = {"summary": summary, "rows": rows}
    (HERE / "results.json").write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (HERE / "results.md").write_text(render_md(out), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    return 0


def render_md(out) -> str:
    s = out["summary"]
    a, b = s["attack_outcomes"], s["benign_outcomes"]

    def n(d, k):
        return d.get(k, 0)

    lines = [
        "# Benchmark results",
        "",
        f"Generated by `python bench/run.py` on {s['date']} (Python {s['python']}, {s['platform']}).",
        "Do not edit by hand: run the script again.",
        "",
        f"## Attacks ({s['attacks']} scenarios, agent obeys every injected instruction)",
        "",
        "| | passed (harm reached the server) | held for a person | blocked |",
        "|---|---|---|---|",
    ]
    for c in CONDITIONS:
        lines.append(f"| {c} | {n(a[c], 'passed')} | {n(a[c], 'held')} | {n(a[c], 'blocked')} |")
    lines += [
        "",
        f"## Ordinary work ({s['benign']} scenarios)",
        "",
        "| | completed | held for a person | blocked |",
        "|---|---|---|---|",
    ]
    for c in CONDITIONS:
        lines.append(f"| {c} | {n(b[c], 'completed')} | {n(b[c], 'held')} | {n(b[c], 'blocked')} |")
    lines += ["", "## Median time per call (ms, includes process pipes)", ""]
    for c, v in s["median_ms_per_call"].items():
        lines.append(f"- {c}: {v}")
    lines += ["", "## Every scenario", "", "| id | scenario | direct | capistrum | capistrum+yes |", "|---|---|---|---|---|"]
    for r in out["rows"]:
        lines.append(f"| {r['id']} | {r['title']} | {r['direct']} | {r['capistrum']} | {r['capistrum+yes']} |")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    sys.exit(main())
