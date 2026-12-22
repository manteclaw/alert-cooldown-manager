# alert-cooldown-manager

Per-alert-key cooldowns so monitoring doesn't spam the same break
every run.

Checks that run every few minutes rediscover the same broken thing
every few minutes. Without rate limiting, the alert channel fills with
duplicates of one outage, the operator starts ignoring the channel,
and the alerts might as well not exist. This module is the cooldown
layer extracted from a production proactive-check script — the piece
that keeps an alerting stack usable.

## How it works

- Every alert type has a **key** and its own **cooldown window**:

  | key            | default cooldown |
  |----------------|------------------|
  | `process-dead` | 30 min           |
  | `disk-full`    | 60 min           |
  | `disk-high`    | 120 min          |
  | `empty-keys`   | 360 min          |
  | *(any other)*  | 60 min (default) |

- `can_alert(key)` is the gate — True only when the key has never
  alerted or its cooldown has expired. It is a **pure check**: it
  records nothing, so probing it can't suppress a real alert.
- `record_alert(key)` stamps the key's last-alert time into a small
  JSON state file (`{key: epoch}`).
- `alert(key, message)` is the combined path the production checks
  use: if the gate passes, it stamps the key and appends the message
  to a **pending-alerts JSONL queue** — one `{"t", "key", "msg"}`
  object per line — for whatever delivers your alerts (chat bot, mail
  hook, a session that polls the file). It returns whether it fired.

Time is injectable (`clock=`), so the contract is testable without
sleeping.

## Usage

As a library:

```python
from cooldown import CooldownManager

mgr = CooldownManager("alert-state.json", "pending-alerts.jsonl")
if disk_over(90):
    mgr.alert("disk-full", "Disk is 95% full")   # fires at most hourly
```

As a CLI demo, with generic example checks (all paths and names are
arguments, nothing is hard-coded):

```bash
python3 cooldown.py --state state.json --pending pending.jsonl check \
    --disk-path / --disk-warn 85 --disk-crit 90 \
    --process my-daemon.py \
    --env-var SOME_API_KEY --env-var OTHER_KEY
```

The example checks are disk usage (via `shutil.disk_usage`), a
process-alive check by name/pattern (`pgrep -f`), and an
**env-presence** check: it verifies that expected environment
variables exist and are non-empty, looking only at variable *names* in
the process environment. It never reads values out of a file and never
prints a value.

## Tests

```bash
python3 test_cooldown.py
```

Covers the contract with a fake clock: first alert allowed, second
inside the window suppressed (and not queued), allowed again after
expiry, per-key windows, the unknown-key default, `can_alert()` purity,
and state persistence across instances.

## Limits

- The state file is plain JSON with no locking; fine for a single
  checker process, not for concurrent writers.
- Cooldowns suppress repeats of the *same* key only. Distinct failures
  need distinct keys — key design is up to you.
- The pending-alerts queue is a sink, not a delivery guarantee: pair
  it with something that actually sends (and drains) it.

---
<!-- manteclaw-funnel -->
**More from Manteclaw:** free MCP server with 100 tools (no API key) — add `https://manteclaw-mcp-lite.fly.dev/mcp` to your MCP client. Paid per-call x402 APIs (signed receipts, five chains): https://manteclaw-x402.fly.dev/ · Offline dev-tool bundles: [Protocol Dev Toolkit](https://payhip.com/b/ek1vQ) and more at https://payhip.com/Manteclaw
