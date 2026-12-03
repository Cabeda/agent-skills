#!/usr/bin/env python3
"""Read the calendar for one day and print the busy map.

Raw event JSON never reaches the model. Source depends on the config `backend`:
  opentodo (default)  the OpenTodo calendar, through `opentodo.py events`: connected
                      Google calendars plus ICS feeds such as the work Outlook/Teams feed.
                      Needs no `gws`.
  todoist             every Google Calendar through `gws`, in parallel, one call each.

Rules (MORNING-PLAN.md step 1):
  - gws only: skip calendars listed in `mirror_calendars` (default "todoist", task mirrors)
  - gws only: skip transparent, cancelled, declined and workingLocation events
  - opentodo only: events marked free and all-day events never reach the contract
  - all-day events are reported but never busy
  - focus/deep-work blocks (eventType focusTime, or a focus-style title) are
    capacity windows, not busy
  - everything else with a start/end time is a hard busy block

Usage:
  busy_map.py [--date YYYY-MM-DD]
  busy_map.py --fixture calendars.json   # {"calendars": {...}, "events": {id: {...}}}
  busy_map.py --merge-opentodo <run>/opentodo-calendar.json --busy <run>/busy.json --out <run>/busy.json
      # folds the OpenTodo calendar (`opentodo.py events`) into a busy map read through gws
  busy_map.py --merge-outlook <run>/outlook.json --busy <run>/busy.json --out <run>/busy.json
      # adds Outlook calendar meetings to the Google busy map; no-op with an
      # `outlook.status` of "not read" when the Outlook file is missing or failed

Exit 0 with ok=true, or exit 2 with ok=false and an error (`opentodo_calendar_failed`
with the OpenTodo error; on the gws path, auth_expired -> run `gws auth login`).
"""

from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path

from _common import (
    BACKEND, DAILY_DELIVERY_H, FOCUS_TITLE, MIRROR_CALENDARS, TZ, WORK_END, WORK_START, hhmm,
    load_json, merge, run_json, to_local,
)

FOCUS = FOCUS_TITLE


def gws(args: list[str]):
    return run_json(["gws", "calendar", *args], timeout=45)


def day_bounds(day: date):
    start = datetime.combine(day, datetime.min.time(), TZ)
    return start, start + timedelta(days=1)


def declined(ev: dict) -> bool:
    return any(a.get("self") and a.get("responseStatus") == "declined"
               for a in ev.get("attendees") or [])


def build(day: date, calendars: list[dict], events: dict, errors: dict) -> dict:
    """Pure part: turn calendar list + per-calendar events into the busy map."""
    meetings, all_day, focus, seen = [], [], [], set()
    read, skipped = [], []
    for cal in calendars:
        cid, name = cal["id"], cal.get("summary") or cal["id"]
        if name.strip().lower() in MIRROR_CALENDARS:
            skipped.append(name)
            continue
        if cid in errors:
            continue
        read.append(name)
        for ev in (events.get(cid) or {}).get("items", []):
            if (ev.get("status") == "cancelled" or ev.get("transparency") == "transparent"
                    or ev.get("eventType") == "workingLocation" or declined(ev)):
                continue
            title = (ev.get("summary") or "(no title)")[:60]
            st, en = ev.get("start") or {}, ev.get("end") or {}
            if "dateTime" not in st:
                if st.get("date"):
                    all_day.append({"what": title, "cal": name})
                continue
            s, e = to_local(st["dateTime"]), to_local(en["dateTime"])
            item = {"s": hhmm(s), "e": hhmm(e), "what": title, "cal": name}
            if ev.get("eventType") == "focusTime" or FOCUS.search(title):
                focus.append(item)
                continue
            key = (s, e, title)
            if key in seen:  # same invite visible through two calendars
                continue
            seen.add(key)
            meetings.append((s, e, item))

    meetings.sort(key=lambda m: m[0])
    busy = merge([(s, e) for s, e, _ in meetings])
    ws = datetime.combine(day, WORK_START, TZ)
    we = datetime.combine(day, WORK_END, TZ)
    secs = sum(max(0, (min(e, we) - max(s, ws)).total_seconds()) for s, e in busy)
    meeting_h = round(secs / 3600, 2)
    return {
        "ok": True,
        "date": day.isoformat(),
        "weekday": day.strftime("%a"),
        "calendars_read": len(read),
        "calendars_failed": [{"cal": c, "error": e} for c, e in errors.items()],
        "mirrors_skipped": skipped,
        "meetings": [m for _, _, m in meetings],
        "busy": [f"{hhmm(s)}-{hhmm(e)}" for s, e in busy],
        "focus_blocks": focus,
        "all_day": all_day,
        "meeting_hours": meeting_h,
        "delivery_budget_h": round(max(0.0, DAILY_DELIVERY_H - meeting_h), 2),
    }


OUTLOOK_TOLERANCE = timedelta(minutes=10)


def _norm_subject(s: str) -> str:
    return " ".join(s.lower().split())


def add_outlook(doc: dict, outlook, day: date, source: str = "outlook") -> dict:
    """Fold Outlook calendar events (outlook_calendar.py contract) into a busy map.

    Google times win: an Outlook event within 10 minutes of a Google meeting with the same
    subject is the same meeting and adds nothing. Outlook-only events become busy blocks.
    The doc always gets an `outlook` status, so the plan can say what was not read.
    `source` names another feed with the same contract (the OpenTodo calendar): it is
    labelled and reported under that name, and it also revives a busy map whose Google
    read failed, so the plan still sees those meetings.
    Events titled like a focus block (`focus_title_regex`) are capacity windows, not
    meetings: they go to `focus_blocks` and never to `busy`.
    """
    status = {"status": "not read", "detail": "", "added": 0, "matched": 0}
    if outlook is None:
        status["detail"] = "no Outlook file for this run"
    elif not outlook.get("ok"):
        status["detail"] = outlook.get("reason") or outlook.get("error", "Outlook read failed")
    else:
        status["status"] = "read"
        if not doc.get("ok"):
            doc.update({"ok": True, "date": day.isoformat(), "weekday": day.strftime("%a"),
                        "google_error": doc.get("error"), "calendars_read": 0,
                        "calendars_failed": [], "mirrors_skipped": [], "focus_blocks": [],
                        "all_day": []})
            doc.pop("error", None)
            doc.pop("fix", None)
        meetings = list(doc.get("meetings", []))
        focus = doc.setdefault("focus_blocks", [])
        for ev in outlook.get("events", []):
            try:
                s, e = to_local(ev["start"]), to_local(ev["end"])
            except (KeyError, ValueError):
                continue
            if s.date() != day:
                continue
            subject = (ev.get("subject") or "(no title)")[:60]
            if FOCUS.search(subject):
                focus.append({"s": hhmm(s), "e": hhmm(e), "what": subject, "cal": source})
                continue
            twin = any(
                _norm_subject(m["what"]) == _norm_subject(subject)
                and abs(datetime.combine(day, datetime.strptime(m["s"], "%H:%M").time(), TZ) - s)
                <= OUTLOOK_TOLERANCE
                for m in meetings if m.get("cal") != source
            )
            if twin:
                status["matched"] += 1
                continue
            meetings.append({"s": hhmm(s), "e": hhmm(e), "what": subject, "cal": source})
            status["added"] += 1
        meetings.sort(key=lambda m: (m["s"], m["e"]))
        spans = [(to_local(f"{day.isoformat()}T{m['s']}:00"), to_local(f"{day.isoformat()}T{m['e']}:00"))
                 for m in meetings]
        busy = merge(spans)
        ws = datetime.combine(day, WORK_START, TZ)
        we = datetime.combine(day, WORK_END, TZ)
        secs = sum(max(0, (min(e, we) - max(s, ws)).total_seconds()) for s, e in busy)
        meeting_h = round(secs / 3600, 2)
        doc.update({
            "meetings": meetings,
            "busy": [f"{hhmm(s)}-{hhmm(e)}" for s, e in busy],
            "meeting_hours": meeting_h,
            "delivery_budget_h": round(max(0.0, DAILY_DELIVERY_H - meeting_h), 2),
        })
    doc[source] = status
    return doc


def fetch_opentodo(day: date) -> dict:
    """The day's busy map from the OpenTodo calendar. No gws."""
    script = str(Path(__file__).resolve().with_name("opentodo.py"))
    feed, err = run_json([sys.executable, script, "events", "--date", day.isoformat()], timeout=60)
    if err or not (feed or {}).get("ok"):
        return {"ok": False, "error": "opentodo_calendar_failed", "detail": err or "events not ok",
                "fix": "check the `opentodo` server in ~/.kiro/settings/mcp.json (or set OPENTODO_URL and OPENTODO_TOKEN)"}
    doc = add_outlook(build(day, [], {}, {}), feed, day, "opentodo")
    doc["calendars_read"] = 1   # the OpenTodo calendar, which already merges Google and the feeds
    return doc


def fetch(day: date) -> dict:
    if BACKEND == "opentodo":
        return fetch_opentodo(day)
    cal_list, err = gws(["calendarList", "list", "--params",
                         json.dumps({"minAccessRole": "reader", "showHidden": True})])
    if err:
        code = "auth_expired" if "invalid_grant" in err else "calendar_list_failed"
        return {"ok": False, "error": code, "detail": err,
                "fix": "gws auth login" if code == "auth_expired" else None}
    calendars = cal_list.get("items", [])
    s, e = day_bounds(day)
    params = {"timeMin": s.isoformat(), "timeMax": e.isoformat(),
              "singleEvents": True, "orderBy": "startTime", "maxResults": 250}

    def one(cal):
        data, err = gws(["events", "list", "--params",
                         json.dumps({**params, "calendarId": cal["id"]})])
        return cal["id"], data, err

    wanted = [c for c in calendars if (c.get("summary") or "").strip().lower() not in MIRROR_CALENDARS]
    events, errors = {}, {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        for cid, data, err in pool.map(one, wanted):
            if err:
                errors[cid] = err
            else:
                events[cid] = data
    names = {c["id"]: c.get("summary") or c["id"] for c in calendars}
    out = build(day, calendars, events, errors)
    out["calendars_failed"] = [{"cal": names.get(c, c), "error": e} for c, e in errors.items()]
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--date", help="local date, default today")
    ap.add_argument("--fixture", help="offline input for tests")
    ap.add_argument("--merge-outlook", metavar="OUTLOOK_JSON",
                    help="fold an Outlook calendar file into an existing busy map (needs --busy)")
    ap.add_argument("--merge-opentodo", metavar="EVENTS_JSON",
                    help="fold `opentodo.py events` output into an existing busy map (needs --busy)")
    ap.add_argument("--busy", help="busy map to update, e.g. <run_dir>/busy.json")
    ap.add_argument("--out", help="write the result here instead of stdout (may equal --busy)")
    args = ap.parse_args(argv)
    day = date.fromisoformat(args.date) if args.date else datetime.now(TZ).date()
    if args.merge_outlook or args.merge_opentodo:
        if not args.busy:
            ap.error("--merge-outlook and --merge-opentodo need --busy")
        base = load_json(args.busy)
        source, path = ("opentodo", args.merge_opentodo) if args.merge_opentodo else ("outlook", args.merge_outlook)
        p = Path(path)
        feed = load_json(str(p)) if p.exists() else None
        out = add_outlook(base, feed, day, source)
    elif args.fixture:
        fx = load_json(args.fixture)
        out = build(day, fx["calendars"], fx.get("events", {}), fx.get("errors", {}))
    else:
        out = fetch(day)
    text = json.dumps(out, ensure_ascii=False, separators=(",", ":"))
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    else:
        print(text)
    return 0 if out.get("ok", True) else 2


if __name__ == "__main__":
    sys.exit(main())
