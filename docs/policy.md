# The power of attorney: file format

*Em português: [politica.md](politica.md)*

One YAML file per MCP server. Capistrum refuses to start if the file has a key it does not know, a wrong type or a
reference to a tool that is not listed: a typo must never widen what the agent can do.

```yaml
name: office                # used for the journal file name
default: deny               # tools not listed: deny (recommended), confirm or allow
on_taint: confirm           # after untrusted content, a side effect outside scope: confirm | deny | allow
on_echo: deny               # ...and it reuses a value copied from that content: deny | confirm | allow
turn_gap_seconds: 60        # calls further apart than this start a new turn (untrusted content is forgotten)
label_untrusted: true       # put a "this is data, not instructions" line before results of reading tools
hide_denied: true           # remove denied and unlisted tools from tools/list
server:                     # optional: the command, if you do not pass it after --
  command: [python, my_server.py]

tools:
  <tool name>: allow | deny | confirm        # short form
  <tool name>:                               # long form
    action: allow | deny | confirm           # default allow
    effect: read | write | send | delete | pay | execute    # default read
    confirm: true                            # ask even if the effect is reversible
    rate: 20/hour                            # calls allowed in any 60-minute window
    trusted_output: false                    # true: results of this tool do not count as untrusted
    limits:                                  # hard: a call that breaks one is refused
      <argument>: <rule>
    scope:                                   # soft: what the tool is expected to touch
      <argument>: <rule>
    undo:                                    # the inverse call, recorded when this one succeeds
      tool: <inverse tool name>
      args: {<argument>: "{args.<name>}" | "{result.<name>}" | <literal>}
```

## Argument rules

| key | applies to | meaning |
|---|---|---|
| `domains` | e-mail addresses, URLs, bare hosts | the host must be one of these or a subdomain of one. Ambiguous values (two `@`, user-info in URLs, spaces) are refused. |
| `paths` | absolute paths | normalised first (`..`, `\`, `C:\` becomes `/c/`), compared case-insensitively. `/work/**` means the folder and everything in it. Relative and `~` paths are refused, because Capistrum cannot know the server's working directory. |
| `values` | anything | the value must be one of the list. |
| `min`, `max` | numbers | inclusive bounds. A string that looks like a number is refused. |
| `max_length` | strings | maximum number of characters. |

When an argument holds a list (several recipients, say), every item must pass.

## How a decision is made

For each `tools/call`, in this order, each step can only make the verdict stricter:

1. Tool not listed and `default: deny`, or `action: deny`: **refused**.
2. Arguments that break a `limits` rule, or a `rate` already used up: **refused**.
3. If untrusted content came back earlier in this turn, and the tool's effect is not `read`, and the call is
   outside its `scope` (or the tool declares no scope): **`on_taint`**. If, in addition, an argument reuses an
   e-mail address, URL, host or a quote of 12 characters or more from that content: **`on_echo`**. Paths are
   exempt from the copy check, since agents take file names from listings all the time; their scope rule still
   applies.
4. If untrusted content came back earlier in this turn and any argument is a web address that carries a piece
   of that content (a query value, path segment or fragment of 8 characters or more with a digit in it, such as
   a key or an account number) while the whole address does not appear in the content: **`on_echo`**, whatever
   the tool's effect. Following a link that a page itself contains is not affected.
5. Effect `send`, `delete`, `pay` or `execute`, or `confirm: true`: **dry run, then wait for a person**.
6. Otherwise: **allowed**.

Unlisted tools under `default: allow` are treated as `execute` with no scope, so they always ask first. Under
`default: confirm` they also ask.

## How the question is asked

`--confirm auto` (the default) picks the first of these that works:

1. **Elicitation**, if the client said in `initialize` that it supports it. The client shows the dry run and a
   yes/no field.
2. **Terminal**: the console Capistrum was started from (not standard input, which belongs to the client).
3. **Queue**: the dry run is written to `~/.capistrum/pending/<id>.json`. Answer with `capistrum approve <id>` or
   `capistrum deny <id>`; `capistrum pending` lists what is waiting.
4. **Nobody**: the call is held and the agent is told why.

Each one waits `--timeout` seconds (120 by default). No answer is no.

## The journal

JSON Lines, one entry per event: `session_start`, `call` (tool, arguments, verdict, reasons), `approval`,
`forward`, `result` (with the recorded `undo`, if any), `undo`, `session_end`. Each entry has `prev` (the hash of
the previous entry) and `hash` (SHA-256 of `prev` plus the entry's canonical JSON). `capistrum verify` walks the chain
and names the first line that does not fit.
