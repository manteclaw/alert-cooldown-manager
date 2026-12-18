#!/usr/bin/env python3
"""Tests for the cooldown contract in cooldown.py.

Uses an injectable fake clock — no sleeping:
- first alert for a key is allowed,
- a second alert inside the cooldown window is suppressed,
- after the window expires the alert is allowed again,
- per-key windows differ, unknown keys use the default,
- can_alert() is a pure check (records nothing),
- state persists across manager instances (it lives in the JSON file).

    python3 test_cooldown.py
"""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).parent
spec = importlib.util.spec_from_file_location("cooldown", HERE / "cooldown.py")
cd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cd)


class FakeClock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


class CooldownTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.state = self.tmp / "state.json"
        self.pending = self.tmp / "pending.jsonl"
        self.clock = FakeClock()
        self.mgr = cd.CooldownManager(self.state, self.pending, clock=self.clock)

    def test_first_alert_allowed_second_suppressed(self):
        self.assertTrue(self.mgr.alert("disk-full", "disk is 95% full"))
        self.assertFalse(self.mgr.alert("disk-full", "disk is 96% full"))
        lines = self.pending.read_text().strip().splitlines()
        self.assertEqual(len(lines), 1)  # only the first was queued
        self.assertEqual(json.loads(lines[0])["key"], "disk-full")

    def test_allowed_again_after_expiry(self):
        self.assertTrue(self.mgr.alert("disk-full", "full"))       # 60m window
        self.clock.advance(59 * 60)
        self.assertFalse(self.mgr.alert("disk-full", "still full"))
        self.clock.advance(61)                                     # now past 60m
        self.assertTrue(self.mgr.alert("disk-full", "still full"))

    def test_per_key_windows_differ(self):
        self.assertTrue(self.mgr.alert("process-dead", "gone"))    # 30m window
        self.assertTrue(self.mgr.alert("empty-keys", "missing"))   # 360m window
        self.clock.advance(31 * 60)
        self.assertTrue(self.mgr.can_alert("process-dead"))
        self.assertFalse(self.mgr.can_alert("empty-keys"))

    def test_unknown_key_uses_default(self):
        self.assertTrue(self.mgr.alert("something-new", "x"))
        self.clock.advance(cd.DEFAULT_COOLDOWN * 60 - 1)
        self.assertFalse(self.mgr.can_alert("something-new"))
        self.clock.advance(2)
        self.assertTrue(self.mgr.can_alert("something-new"))

    def test_can_alert_is_pure(self):
        self.assertTrue(self.mgr.can_alert("disk-high"))
        self.assertTrue(self.mgr.can_alert("disk-high"))  # still true: nothing stamped
        self.assertFalse(self.state.exists())

    def test_state_persists_across_instances(self):
        self.assertTrue(self.mgr.alert("disk-high", "warm"))
        other = cd.CooldownManager(self.state, self.pending, clock=self.clock)
        self.assertFalse(other.can_alert("disk-high"))

    def test_record_alert_stamps(self):
        self.mgr.record_alert("disk-full")
        self.assertFalse(self.mgr.can_alert("disk-full"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
