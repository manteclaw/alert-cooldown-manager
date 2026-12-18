#!/usr/bin/env python3
"""Per-alert-key cooldowns so monitoring doesn't spam the same break
every run.

Checks that run every few minutes discover the same broken thing every
few minutes. Without rate limiting, the alert channel fills with
duplicates and the operator starts ignoring it — the alerts might as
well not exist. This module is the cooldown layer extracted from a
production proactive-check script:

- Each alert type has its own key and its own cooldown window
  (defaults: ``process-dead`` 30m, ``disk-full`` 60m, ``disk-high``
  120m, ``empty-keys`` 360m; unlisted keys fall back to 60m).
- ``can_alert(key)`` is the gate: True only when the key has never
  alerted or its cooldown has expired. It is a pure check — it does
  not stamp anything.
- ``record_alert(key)`` stamps the key's last-alert time into a JSON
  state file.
- ``alert(key, message)`` is the combined path the production checks
  use: if the gate passes, stamp the key and append the message to a
  pending-alerts JSONL queue (one ``{"t", "key", "msg"}`` object per
  line) for whatever delivers alerts; return whether it fired.

Time is injectable (``clock=``), which is what makes the cooldown
contract testable without sleeping.

CLI demo (generic example checks, all paths/names parameterized):

    python3 cooldown.py --state state.json --pending pending.jsonl check \
        --disk-path / --disk-warn 85 --disk-crit 90 \
        --process my-daemon.py --env-var SOME_API_KEY --env-var OTHER_KEY

The env check is presence-only: it looks at variable *names* in the
environment and reports which expected ones are missing or empty. It
never reads a value out of a file and never prints a value.
"""
import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_COOLDOWNS = {  # minutes, per alert key
    "process-dead": 30,
    "disk-full": 60,
    "disk-high": 120,
    "empty-keys": 360,
}
DEFAULT_COOLDOWN = 60  # minutes, for keys not in the table


class CooldownManager:
    def __init__(self, state_path, pending_path=None, cooldowns=None,
                 default_cooldown=DEFAULT_COOLDOWN, clock=time.time):
        self.state_path = Path(state_path)
        self.pending_path = Path(pending_path) if pending_path else None
        self.cooldowns = {**DEFAULT_COOLDOWNS, **(cooldowns or {})}
        self.default_cooldown = default_cooldown
        self.clock = clock

    # -- state ---------------------------------------------------------
    def _load(self):
        if self.state_path.exists():
            return json.loads(self.state_path.read_text())
        return {}

    def _save(self, state):
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps(state, indent=1))

    # -- the gate ------------------------------------------------------
    def cooldown_seconds(self, key):
        return self.cooldowns.get(key, self.default_cooldown) * 60

    def can_alert(self, key):
        """True if `key` has never alerted or its cooldown has expired.
        Pure check: records nothing."""
        last = self._load().get(key, 0)
        return self.clock() - last >= self.cooldown_seconds(key)

    def record_alert(self, key):
        state = self._load()
        state[key] = self.clock()
        self._save(state)

    def alert(self, key, message):
        """Fire an alert if the cooldown gate passes: stamp the key and
        append the message to the pending-alerts JSONL queue.
        Returns True if the alert fired."""
        if not self.can_alert(key):
            return False
        self.record_alert(key)
        if self.pending_path is not None:
            self.pending_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.pending_path, "a") as f:
                f.write(json.dumps({
                    "t": datetime.fromtimestamp(self.clock(), timezone.utc).isoformat(),
                    "key": key,
                    "msg": message,
                }) + "\n")
        print(f"ALERT [{key}]: {message}")
        return True


# ----------------------------------------------------------------------
# Generic example checks (used by the CLI demo)
# ----------------------------------------------------------------------

def check_disk(mgr, path="/", warn=85, crit=90):
    """Alert 'disk-full' above crit%, 'disk-high' above warn%."""
    import shutil
    pct = round(shutil.disk_usage(path).used / shutil.disk_usage(path).total * 100)
    if pct > crit:
        mgr.alert("disk-full", f"Disk {path} is {pct}% full")
        return False, f"{pct}%"
    if pct > warn:
        mgr.alert("disk-high", f"Disk {path} at {pct}% — approaching limit")
    return True, f"{pct}%"


def check_process(mgr, pattern):
    """Alert 'process-dead' when no process matches `pattern`."""
    r = subprocess.run(["pgrep", "-f", pattern], capture_output=True, timeout=5)
    if r.returncode != 0:
        mgr.alert("process-dead", f"Process not running: {pattern}")
        return False, "not running"
    return True, "active"


def check_env_presence(mgr, names):
    """Alert 'empty-keys' when expected env vars are missing/empty.

    Presence-only: inspects variable names in the process environment;
    never reads values from files and never prints a value.
    """
    missing = [n for n in names if not os.environ.get(n)]
    if missing:
        mgr.alert("empty-keys", f"Missing/empty env vars: {', '.join(missing[:3])}")
        return False, f"{len(missing)} missing"
    return True, "all set"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--state", default="alert-state.json")
    ap.add_argument("--pending", default="pending-alerts.jsonl")
    sub = ap.add_subparsers(dest="cmd", required=True)
    chk = sub.add_parser("check", help="run the generic example checks once")
    chk.add_argument("--disk-path", default="/")
    chk.add_argument("--disk-warn", type=int, default=85)
    chk.add_argument("--disk-crit", type=int, default=90)
    chk.add_argument("--process", action="append", default=[],
                     help="process name/pattern that must be alive (repeatable)")
    chk.add_argument("--env-var", action="append", default=[],
                     help="env var that must be present and non-empty (repeatable)")
    args = ap.parse_args(argv)

    mgr = CooldownManager(args.state, args.pending)
    results = {"disk": check_disk(mgr, args.disk_path, args.disk_warn, args.disk_crit)}
    for pattern in args.process:
        results[f"process:{pattern}"] = check_process(mgr, pattern)
    if args.env_var:
        results["env"] = check_env_presence(mgr, args.env_var)
    healthy = sum(1 for ok, _ in results.values() if ok)
    print(f"Checks: {healthy}/{len(results)} healthy")
    for name, (ok, detail) in results.items():
        print(f"  {'OK ' if ok else 'BAD'} {name}: {detail}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
