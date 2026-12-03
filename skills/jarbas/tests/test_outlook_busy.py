"""Offline tests for adding Outlook calendar meetings to the busy map.

Run: python3 -m unittest discover -s tests
"""
import os
import sys
import unittest
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
os.environ["JARBAS_CONFIG"] = str(HERE / "config.test.json")  # same config as test_scripts.py
sys.path.insert(0, str(HERE.parent / "scripts"))
import busy_map  # noqa: E402

DAY = date(2026, 11, 16)


def base():
    return {
        "ok": True,
        "date": DAY.isoformat(),
        "meetings": [{"s": "10:00", "e": "11:00", "what": "Sync", "cal": "Work"}],
        "busy": ["10:00-11:00"],
        "focus_blocks": [],
        "meeting_hours": 1.0,
        "delivery_budget_h": 4.0,
    }


class AddOutlook(unittest.TestCase):
    def test_same_meeting_in_both_sources_adds_nothing(self):
        out = busy_map.add_outlook(base(), {"ok": True, "events": [
            {"subject": "Sync", "start": "2026-11-16T10:00", "end": "2026-11-16T11:00"}]}, DAY)
        self.assertEqual(out["outlook"], {"status": "read", "detail": "", "added": 0, "matched": 1})
        self.assertEqual(out["busy"], ["10:00-11:00"])
        self.assertEqual(len(out["meetings"]), 1)

    def test_outlook_only_meeting_becomes_busy_and_moves_the_budget(self):
        out = busy_map.add_outlook(base(), {"ok": True, "events": [
            {"subject": "Town hall", "start": "2026-11-16T14:00", "end": "2026-11-16T14:30"}]}, DAY)
        self.assertEqual(out["outlook"]["added"], 1)
        self.assertEqual(out["busy"], ["10:00-11:00", "14:00-14:30"])
        self.assertEqual(out["meeting_hours"], 1.5)
        self.assertEqual(out["delivery_budget_h"], 3.5)
        self.assertEqual(out["meetings"][-1]["cal"], "outlook")

    def test_rounded_outlook_time_still_counts_as_the_same_meeting(self):
        out = busy_map.add_outlook(base(), {"ok": True, "events": [
            {"subject": "sync", "start": "2026-11-16T10:05", "end": "2026-11-16T11:00"}]}, DAY)
        self.assertEqual(out["outlook"]["matched"], 1)
        self.assertEqual(len(out["meetings"]), 1)

    def test_other_day_events_are_ignored(self):
        out = busy_map.add_outlook(base(), {"ok": True, "events": [
            {"subject": "Tomorrow", "start": "2026-11-17T09:00", "end": "2026-11-17T09:30"}]}, DAY)
        self.assertEqual(out["outlook"]["added"], 0)
        self.assertEqual(out["busy"], ["10:00-11:00"])

    def test_missing_file_leaves_google_map_and_says_not_read(self):
        out = busy_map.add_outlook(base(), None, DAY)
        self.assertEqual(out["outlook"]["status"], "not read")
        self.assertEqual(out["busy"], ["10:00-11:00"])
        self.assertEqual(out["meeting_hours"], 1.0)

    def test_failed_outlook_read_carries_the_reason(self):
        out = busy_map.add_outlook(base(), {"ok": False, "reason": "Outlook has no window"}, DAY)
        self.assertEqual(out["outlook"]["status"], "not read")
        self.assertIn("no window", out["outlook"]["detail"])


if __name__ == "__main__":
    unittest.main()
