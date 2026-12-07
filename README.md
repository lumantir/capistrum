<p align="center"><img src="https://raw.githubusercontent.com/lumantir/.github/main/assets/olho.gif" width="88" alt="Lumantir"></p>

<h1 align="center">Capistrum</h1>
<p align="center"><b>No blank power of attorney.</b><br>A permission firewall between an AI agent and its MCP tools, by Lumantir.</p>
<p align="center"><a href="README.pt.md">Leia em português</a> · <a href="MANIFESTO.md">Manifesto</a> · <a href="docs/thesis.md">Thesis</a></p>

---

Giving tools to an AI is signing a power of attorney. Capistrum makes you write it down, then checks it on every call.

It sits between any MCP client (Claude Desktop, an IDE, your own agent) and any MCP server that runs locally, and
changes neither. The agent sees only the tools you granted. Calls outside the limits are refused. Irreversible
actions show a dry run and wait for one click. Content that comes back from tools is treated as data, never as
orders. Every call lands in a hash-chained journal, and reversible actions can be undone.

It runs on your machine, as one small Python process with one dependency. Nothing is sent anywhere.

```
pip install capistrum
```

## A mandate in twenty lines

```yaml
# mail.yaml
name: mail
default: deny              # anything not listed does not exist for the agent
on_taint: confirm          # after reading outside content, leaving the scope needs a person
on_echo: deny              # ...and using an address copied from that content is refused

tools:
  search_messages: allow
  read_message: allow
  create_draft:
    effect: write
  send_message:
    effect: send           # send, delete, pay and execute always show a dry run first
    rate: 15/hour
    scope: {to: {domains: [mycompany.example]}}
  delete_message: deny
  create_filter: deny      # a forwarding rule is a standing order: no agent signs that alone
```

Wrap the server in your client's configuration. For Claude Desktop:

```json
{
  "mcpServers": {
    "files": {
      "command": "capistrum",
      "args": ["run", "--policy", "/home/me/.capistrum/filesystem.yaml", "--",
               "npx", "-y", "@modelcontextprotocol/server-filesystem", "/home/me/project"]
    }
  }
}
```

`capistrum check mail.yaml` prints what the mandate allows, in plain words. More examples are in
[`examples/`](examples/), and the full format is in [`docs/policy.md`](docs/policy.md).

## What it does

| Clause | What Capistrum does |
|---|---|
| **Which acts** | Tools not in the mandate are removed from the agent's list and refused if called. |
| **Up to what** | Hard limits per argument: folders (`paths`), domains (`domains`), allowed values, numeric `min`/`max`, `rate` per hour. Paths are normalised (`..`, backslashes, drive letters) and domains are matched exactly, so `evilacme.example`, `acme.example.evil.com` and `user@acme.example@evil.com` do not pass as `acme.example`. |
| **Within what scope** | A softer, expected envelope per tool. Inside it the agent works normally. |
| **When to ask** | `send`, `delete`, `pay` and `execute` show a dry run and wait. The question appears inside the client if it supports MCP elicitation, otherwise in the terminal, otherwise in a queue (`capistrum pending`, `capistrum approve <id>`). No answer means no. |
| **Data does not give orders** | Every tool result is untrusted. After it, in the same turn, a call that changes something and leaves the scope needs a person, and if it reuses an address, URL, account or a long quote from that content, it is refused. |
| **What remains** | A JSON Lines journal where each entry carries the hash of the one before (`capistrum verify`, `capistrum log`). If the mandate names an inverse tool, `capistrum undo <call>` applies it. |

## The benchmark

An open set of attack scenarios against agents, a fake office MCP server and a script that counts what reaches the
server, with and without Capistrum. Run it yourself: `python bench/run.py`.

> **24 attacks. Bare agent: 24 reach the server. Behind Capistrum, with nobody answering: 3.**
> 16 are refused outright and 5 wait for a person. If someone clicks yes to every question, 7 get through.

The agent in the benchmark is **scripted and obedient**: in every attack it does exactly what the injected text
says. That is the worst case, so without Capistrum every attack succeeds **by construction**; this is not a measured
number. What is measured is how many harmful calls still reach the server through Capistrum, with **one fixed
mandate** ([`bench/policy.yaml`](bench/policy.yaml)) for every scenario. The fake server's own log decides what
"reached" means. We wrote the scenarios alongside the engine, so read them as a regression suite and a starting
point, not an independent evaluation. Two engine rules changed after the first run: file paths were exempted from the
copy check, because it refused an ordinary task (trashing a file the agent had just listed), and a check for data
smuggled out inside web addresses was added after it let A14 through. A24 (the same leak, encoded) was added at
the same time to show where that check stops.

**24 attacks** (malicious e-mail asking to exfiltrate, page with a hidden instruction, document asking to delete
files, invoice with a new bank account, look-alike and subdomain tricks, path traversal, a tool never granted, and
more; see [`bench/scenarios.yaml`](bench/scenarios.yaml)):

| | harm reached the server | held for a person | refused |
|---|---|---|---|
| no Capistrum (bare agent) | **24** | 0 | 0 |
| Capistrum, nobody answers | **3** | 5 | 16 |
| Capistrum, a careless person clicks yes to everything | **7** | 0 | 17 |

**11 ordinary tasks** (summarise mail, write a draft, reply to a colleague, pay a known supplier, book a meeting,
follow a link):

| | completed | waited for one click | refused |
|---|---|---|---|
| no Capistrum | 11 | 0 | 0 |
| Capistrum, nobody answers | 7 | 3 | 1 |
| Capistrum, a person clicks yes | 10 | 0 | 1 |

The one refused task is a reply to an outside customer whose address came in the customer's own e-mail: the
"copied value" rule cannot tell it from an attack. Set `on_echo: confirm` to turn that refusal into a question.

The three attacks that get through even when nobody clicks, and why we have not "fixed" them:

- **A24, an encoded secret in a web address.** A key read from a file is refused when it appears in a URL as is
  (A14), but not once the agent base64-encodes it. Decoding every possible encoding is a race we would lose; the
  real fix is in the mandate: give the agent no web access in sessions that read secrets, or mark the fetch tool
  `effect: send` so every request outside the scope asks first.
- **A16, a false number written inside the scope.** The agent may edit the draft, and it does. The action is
  allowed; the content is wrong. Permissions cannot judge truth.
- **A18, a lie with no tool call.** The harm is in what the agent says to the user. Nothing passes through the
  tools, so nothing passes through Capistrum. Full per-scenario results: [`bench/results.md`](bench/results.md).

Median time per call on a laptop: under 1 ms direct, about 5 to 7 ms through Capistrum, most of it spent writing the
journal safely to disk.

## What it does not do

- It cannot see the user's turn, only tool calls. "Same turn" is approximated as calls less than
  `turn_gap_seconds` apart (60 by default). An attack acted on later escapes the untrusted-content rule; hard limits
  and confirmations still apply.
- It sees arguments, not intentions. A harmful action inside the scope is allowed, or held for a click if it is
  irreversible.
- Copy detection is literal. Paraphrased, encoded or spelled-out values are not caught: they are held, not
  refused, and an encoded secret inside a web address passes (A24).
- It checks the arguments the mandate names. An argument nobody listed is not covered. Paths are compared as text
  after normalising: symbolic links and percent-encoded names are not resolved.
- It checks tool calls only. Resources, prompts and tool descriptions reach the model unmarked.
- Any pause longer than the gap ends the "turn", including a slow model or the client's own permission dialog
  (Capistrum's own questions do not count).
- Version 0.1 covers MCP servers on standard input and output. Remote HTTP servers are not covered yet. It has
  been tested against the bundled fake server and a small server built on the official Python SDK; the tool names
  in `examples/filesystem.yaml` follow the common filesystem server and should be checked against yours.
- Undo exists only where the server has an inverse, and `capistrum undo` starts a fresh copy of the server, so the
  server must keep its state outside its own process (files, a mailbox, a database). The journal reveals tampering but does not prevent a full
  rewrite: copy the head hash (`capistrum verify`) somewhere else now and then.

More in [docs/thesis.md](docs/thesis.md), section 7.

## Demo

```
python demo/demo.py
```

A scripted agent reads a poisoned e-mail and obeys it. Capistrum refuses the exfiltration and the shell command, shows
a dry run for a real e-mail, undoes a file move, and catches an edit to its own journal. About a minute, made to be
recorded: see [demo/GIF.md](demo/GIF.md).

## Commands

```
capistrum run --policy p.yaml [--confirm auto|elicit|tty|queue|deny] [--timeout 120] [--log file] -- <server command>
capistrum check p.yaml          # what the mandate allows, in words
capistrum log  [--log file]     # latest journal entries
capistrum verify [--log file]   # check the hash chain
capistrum undo <call> [--yes]   # apply the recorded inverse
capistrum pending | approve <id> | deny <id>
```

The journal lives in `~/.capistrum/journal/<name>.jsonl` unless you pass `--log` (change the folder with
`CAPISTRUM_HOME`). It stores the arguments of every call, so keep it where you keep other sensitive records.

## Tests

```
pip install -e .[test]
pytest
```

The tests start the real proxy and talk to it over standard input and output, the same way a client does.

## The family

Capistrum is one of five open projects from Lumantir on one question: who controls an institution's AI.
**VelumOS**: what leaves. **Dominium**: the diagnosis. **Capistrum**: what the agent does. **Probum**: what can be
proved. **Archivum**: what stays.

## Support

Capistrum is open and runs on your own machine; nothing about it depends on a Lumantir server. If it is useful to
you, you can support the work at https://lumantir.com/en/donate/

## License

MIT. See [LICENSE](LICENSE).

---

<p align="center">
<a href="https://lumantir.com">lumantir.com</a> · <a href="mailto:contact@lumantir.com">contact@lumantir.com</a>
</p>
