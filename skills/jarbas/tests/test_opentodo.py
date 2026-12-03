"""Offline tests for the OpenTodo backend. Run: python3 -m unittest discover -s tests"""

import os
import sys
import unittest
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
os.environ["JARBAS_CONFIG"] = str(HERE / "config.test.json")
sys.path.insert(0, str(HERE.parent / "scripts"))

import _common  # noqa: E402
import check_plan  # noqa: E402
import opentodo  # noqa: E402
import select_today  # noqa: E402

RAW = {
    "id": "t1", "priority": 2, "project_id": "pw", "completed": False,
    "untrusted_text": {"title": "Write about MCP", "project": "Work", "labels": ["capability"]},
    "due": {"date": "2026-11-13", "time": "10:00"}, "estimate_minutes": 90,
    "recurrence": "every weekday",
}


class Normalise(unittest.TestCase):
    def test_task_shape(self):
        t = opentodo.normalise_task(RAW, focus=["x", "t1"])
        self.assertEqual(t["content"], "Write about MCP")
        self.assertEqual(t["priority"], 3)               # OpenTodo p2 = Todoist API 3
        self.assertEqual(t["due"]["datetime"], "2026-11-13T10:00:00")
        self.assertTrue(t["due"]["isRecurring"])
        self.assertEqual(t["duration"], {"amount": 90, "unit": "minute"})
        self.assertEqual(t["dayOrder"], 1)
        self.assertEqual(t["projectId"], "pw")

    def test_date_only_no_project_no_estimate(self):
        raw = {"id": "t2", "priority": 4, "completed": False,
               "untrusted_text": {"title": "Buy an umbrella"}, "due": {"date": "2026-11-12"}}
        t = opentodo.normalise_task(raw)
        self.assertEqual(t["projectId"], opentodo.INBOX_ID)
        self.assertIsNone(t["due"]["datetime"])
        self.assertFalse(t["due"]["isRecurring"])
        self.assertIsNone(t["duration"])
        self.assertNotIn("dayOrder", t)

    def test_projects_include_inbox(self):
        out = opentodo.normalise_projects([{"id": "pw", "untrusted_text": {"name": "Work"}}])
        self.assertEqual([p["name"] for p in out["results"]], ["Inbox", "Work"])

    def test_calendar_contract_skips_all_day_and_free(self):
        day = date(2026, 12, 2)
        events = [
            {"all_day": False, "free": False, "start": {"date": "2026-12-02", "time": "11:00"},
             "end": {"date": "2026-12-02", "time": "13:45"}, "untrusted_text": {"summary": "Diva"}},
            {"all_day": True, "start": {"date": "2026-12-02"}, "end": {"date": "2026-12-03"},
             "untrusted_text": {"summary": "Birthday"}},
            {"all_day": False, "free": True, "start": {"date": "2026-12-02", "time": "15:00"},
             "end": {"date": "2026-12-02", "time": "16:00"}, "untrusted_text": {"summary": "FYI"}},
        ]
        out = opentodo.to_outlook_contract(events, day, day)
        self.assertEqual([e["subject"] for e in out["events"]], ["Diva"])
        self.assertEqual(out["events"][0]["start"], "2026-12-02T11:00")

    def test_calendar_converts_event_zone(self):
        ev = [{"all_day": False, "free": False,
               "start": {"date": "2026-06-02", "time": "11:00", "tz": "America/New_York"},
               "end": {"date": "2026-06-02", "time": "12:00", "tz": "America/New_York"},
               "untrusted_text": {"summary": "Sync", "location": "Teams"}}]
        out = opentodo.to_outlook_contract(ev, date(2026, 6, 2), date(2026, 6, 2), "Europe/Lisbon")
        self.assertEqual(out["events"][0]["start"], "2026-06-02T16:00")
        self.assertEqual(out["events"][0]["end"], "2026-06-02T17:00")

    def test_sse_framing(self):
        self.assertEqual(opentodo.Client._payload('event: message\ndata: {"a": 1}\n\n'), {"a": 1})


class CalendarMerge(unittest.TestCase):
    def test_opentodo_events_revive_a_failed_google_read(self):
        import busy_map  # noqa: PLC0415
        failed = {"ok": False, "error": "auth_expired", "fix": "gws auth login"}
        feed = {"ok": True, "events": [
            {"subject": "Focus", "start": "2026-12-02T11:00", "end": "2026-12-02T14:00"},
            {"subject": "Analytics Alliance", "start": "2026-12-02T10:00", "end": "2026-12-02T11:00"}]}
        out = busy_map.add_outlook(failed, feed, date(2026, 12, 2), "opentodo")
        self.assertTrue(out["ok"])
        self.assertEqual(out["busy"], ["10:00-11:00"])          # the focus block is capacity, not busy
        self.assertEqual([f["what"] for f in out["focus_blocks"]], ["Focus"])
        self.assertEqual(out["opentodo"]["added"], 1)
        self.assertEqual({m["cal"] for m in out["meetings"]}, {"opentodo"})
        self.assertNotIn("error", out)


class OpenTodoCalendarBackend(unittest.TestCase):
    """With backend opentodo the busy map comes from opentodo.py events and never calls gws."""

    FEED = {"ok": True, "events": [
        {"subject": "Standup", "start": "2026-12-02T09:30", "end": "2026-12-02T09:45"},
        {"subject": "Focus", "start": "2026-12-02T11:00", "end": "2026-12-02T14:00"}]}

    def setUp(self):
        import busy_map  # noqa: PLC0415
        self.busy_map = busy_map
        self.real_run_json, self.real_gws, self.real_backend = busy_map.run_json, busy_map.gws, busy_map.BACKEND
        self.cmds = []
        busy_map.gws = lambda args: self.fail("gws must not run on the opentodo backend")
        busy_map.BACKEND = "opentodo"

    def tearDown(self):
        self.busy_map.run_json, self.busy_map.gws, self.busy_map.BACKEND = (
            self.real_run_json, self.real_gws, self.real_backend)

    def _feed(self, data, err=None):
        def fake(cmd, timeout=60):
            self.cmds.append(cmd)
            return data, err
        self.busy_map.run_json = fake

    def test_busy_map_is_built_from_the_opentodo_feed(self):
        self._feed(self.FEED)
        out = self.busy_map.fetch(date(2026, 12, 2))
        self.assertTrue(out["ok"])
        self.assertEqual(out["busy"], ["09:30-09:45"])
        self.assertEqual(out["focus_blocks"][0]["what"], "Focus")
        self.assertEqual(out["opentodo"]["status"], "read")
        self.assertEqual(out["calendars_read"], 1)
        self.assertEqual(self.cmds[0][2:], ["events", "--date", "2026-12-02"])

    def test_a_failed_read_is_reported_not_empty(self):
        self._feed(None, "HTTP 401")
        out = self.busy_map.fetch(date(2026, 12, 2))
        self.assertFalse(out["ok"])
        self.assertEqual(out["error"], "opentodo_calendar_failed")
        self.assertIn("HTTP 401", out["detail"])


class Pipeline(unittest.TestCase):
    """Normalised OpenTodo data flows through the unchanged selectors."""

    def test_select_and_check(self):
        tasks = [opentodo.normalise_task(RAW)]
        names = {"pw": "Work"}
        board = select_today.select(tasks, names, limit=3)
        self.assertEqual(board["committed"][0]["id"], "t1")
        self.assertEqual(board["committed"][0]["bucket"], "capability")
        self.assertEqual(board["committed"][0]["dur"], 90)
        out = check_plan.check(tasks, names, None, _common.to_local("2026-11-13T00:00:00"), date(2026, 11, 13))
        self.assertTrue(out["ok"], out)

    def test_backend_switch(self):
        today, projects = _common.backend_cmds("opentodo")
        self.assertTrue(today[1].endswith("opentodo.py") and today[2] == "today")
        self.assertEqual(projects[2], "projects")
        self.assertEqual(_common.backend_cmds("todoist")[0][:2], ["td", "today"])
        with self.assertRaises(SystemExit):
            _common.backend_cmds("nope")


if __name__ == "__main__":
    unittest.main()
