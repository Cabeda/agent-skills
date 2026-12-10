#!/usr/bin/env python3
"""OpenTodo backend for the jarbas scripts (stdlib only).

OpenTodo has no CLI here, but its MCP server answers plain JSON-RPC over HTTP.
This script reads it and prints the same JSON shapes as the Todoist CLI, so
select_today.py, check_plan.py, busy_map.py and the overlays run unchanged:

  opentodo.py today      like `td today --json --full --all`  -> {"results": [...]}
  opentodo.py projects   like `td project list --json`        -> {"results": [...]}
  opentodo.py events [--date YYYY-MM-DD] [--days N]
                         calendar events in the outlook.json contract
                         ({"ok": true, "events": [{"subject", "start", "end"}]})

It only reads. Writes go through the MCP tools the agent already has
(`schedule_tasks`, `update_tasks`, `create_tasks`, ...); see BACKENDS.md.

Connection, first match wins:
  $OPENTODO_URL + $OPENTODO_TOKEN
  the `opentodo` server in ~/.kiro/settings/mcp.json
  the `opentodo` server in ~/.config/opencode/opencode.json
The token is never printed.

Field mapping (OpenTodo -> Todoist shape):
  title -> content            priority 1 (highest) -> 4     estimate_minutes -> duration
  due.date/time -> due.date/datetime   recurrence -> due.isRecurring/string
  no project -> project "Inbox" (id "inbox")   today's focus order -> dayOrder
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

INBOX_ID = "inbox"
PAGE = 200
MAX_PAGES = 10


class OpenTodoError(Exception):
    pass


# ---------- connection ----------------------------------------------------------

def _server_from_files() -> dict | None:
    home = Path.home()
    for path, pick in (
        (home / ".kiro" / "settings" / "mcp.json", lambda d: (d.get("mcpServers") or {}).get("opentodo")),
        (home / ".config" / "opencode" / "opencode.json",
         lambda d: ((d.get("mcp") or {}).get("servers") or {}).get("opentodo")),
    ):
        try:
            server = pick(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
        if server and server.get("url"):
            return server
    return None


def _resolve_placeholders(value: str) -> str:
    """Expand OpenCode's `{file:/path}` and `{env:VAR}` header placeholders."""
    def expand(match: re.Match) -> str:
        kind, ref = match.group(1), match.group(2)
        if kind == "file":
            try:
                return Path(ref).expanduser().read_text(encoding="utf-8").strip()
            except OSError:
                return ""
        return os.environ.get(ref, "")

    return re.sub(r"\{(file|env):([^}]+)\}", expand, value)


def connection() -> tuple[str, dict]:
    """(url, headers) for the OpenTodo MCP server."""
    url, token = os.environ.get("OPENTODO_URL"), os.environ.get("OPENTODO_TOKEN")
    if url and token:
        return url, {"Authorization": f"Bearer {token}"}
    server = _server_from_files()
    if not server:
        raise OpenTodoError("no OpenTodo server: set OPENTODO_URL and OPENTODO_TOKEN, "
                            "or add an `opentodo` MCP server to the kiro or opencode config")
    headers = {str(k): _resolve_placeholders(str(v)) for k, v in (server.get("headers") or {}).items()}
    return server["url"], headers


class Client:
    def __init__(self, url: str | None = None, headers: dict | None = None, timeout: int = 30):
        if url is None:
            url, headers = connection()
        self.url, self.headers, self.timeout = url, headers or {}, timeout
        self._id = 0
        self._ready = False
        self._session: str | None = None

    def _post(self, body: dict, session: str | None = None):
        h = {"Content-Type": "application/json",
             "Accept": "application/json, text/event-stream", **self.headers}
        if session:
            h["Mcp-Session-Id"] = session
        req = urllib.request.Request(self.url, data=json.dumps(body).encode(), headers=h, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return r.headers.get("Mcp-Session-Id"), r.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            raise OpenTodoError(f"HTTP {exc.code} from OpenTodo (token expired or wrong?)") from None
        except (urllib.error.URLError, OSError) as exc:
            raise OpenTodoError(f"OpenTodo unreachable: {getattr(exc, 'reason', exc)}") from None

    @staticmethod
    def _payload(raw: str) -> dict:
        raw = raw.strip()
        if raw.startswith("event:") or raw.startswith("data:"):  # SSE framing
            data = [ln[5:].strip() for ln in raw.splitlines() if ln.startswith("data:")]
            raw = data[-1] if data else "{}"
        return json.loads(raw)

    def _open(self) -> None:
        """Initialise once. The server is stateless today; use a session id if it ever sends one."""
        if self._ready:
            return
        self._session, _ = self._post({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {
            "protocolVersion": "2025-03-26", "capabilities": {},
            "clientInfo": {"name": "jarbas", "version": "1"}}})
        if self._session:
            self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, self._session)
        self._ready = True

    def call(self, tool: str, **arguments) -> dict:
        self._open()
        self._id += 1
        body = {"jsonrpc": "2.0", "id": self._id, "method": "tools/call",
                "params": {"name": tool, "arguments": arguments}}
        _, raw = self._post(body, self._session)
        doc = self._payload(raw)
        if "error" in doc:
            raise OpenTodoError(f"{tool}: {doc['error'].get('message', doc['error'])}"[:300])
        result = doc.get("result") or {}
        text = "".join(c.get("text", "") for c in result.get("content", []) if c.get("type") == "text")
        if result.get("isError"):
            raise OpenTodoError(f"{tool}: {text[:300]}")
        try:
            return json.loads(text)
        except ValueError:
            raise OpenTodoError(f"{tool}: reply was not JSON") from None


# ---------- normalisation (pure) ------------------------------------------------

def normalise_task(t: dict, focus: list[str] | None = None) -> dict:
    text = t.get("untrusted_text") or {}
    due = t.get("due") or {}
    recurrence = t.get("recurrence")
    out = {
        "id": t["id"],
        "content": text.get("title", ""),
        "description": text.get("description", ""),
        "projectId": t.get("project_id") or INBOX_ID,
        "sectionId": t.get("section_id"),
        "labels": list(text.get("labels") or []),
        "priority": 5 - int(t.get("priority") or 4),   # OpenTodo 1 = highest, Todoist API 4 = p1
        "checked": bool(t.get("completed")),
        "isDeleted": False,
        "due": None,
        "duration": None,
    }
    if due.get("date"):
        out["due"] = {
            "date": due["date"],
            "datetime": f"{due['date']}T{due['time']}:00" if due.get("time") else None,
            "isRecurring": bool(recurrence),
            "string": recurrence or (f"{due['date']} {due['time']}" if due.get("time") else due["date"]),
        }
    if t.get("estimate_minutes"):
        out["duration"] = {"amount": int(t["estimate_minutes"]), "unit": "minute"}
    if focus and t["id"] in focus:
        out["dayOrder"] = focus.index(t["id"])
    return out


def normalise_projects(projects: list[dict]) -> dict:
    rows = [{"id": INBOX_ID, "name": "Inbox"}]
    for p in projects:
        rows.append({"id": p["id"], "name": (p.get("untrusted_text") or {}).get("name", p["id"])})
    return {"results": rows}


def _local(day: str, clock: str, src_tz: str | None, tz: str) -> datetime:
    """Wall time in the event's own zone -> naive wall time in the configured zone."""
    dt = datetime.fromisoformat(f"{day}T{clock}").replace(tzinfo=ZoneInfo(src_tz or tz))
    return dt.astimezone(ZoneInfo(tz)).replace(tzinfo=None)


def to_outlook_contract(events: list[dict], day_from: date, day_to: date, tz: str = "UTC") -> dict:
    """Timed, busy events as {subject, start, end} in naive local ISO (the configured zone).

    ICS calendars carry their own zone (a Teams invite says Europe/London), so each
    time is converted instead of copied.
    """
    out = []
    for ev in events:
        if ev.get("all_day") or ev.get("free"):
            continue
        s, e = ev.get("start") or {}, ev.get("end") or {}
        if not (s.get("date") and s.get("time") and e.get("date") and e.get("time")):
            continue
        start = _local(s["date"], s["time"], s.get("tz"), tz)
        end = _local(e["date"], e["time"], e.get("tz"), tz)
        if not day_from <= start.date() <= day_to:
            continue
        out.append({"subject": (ev.get("untrusted_text") or {}).get("summary", "(no title)"),
                    "start": start.strftime("%Y-%m-%dT%H:%M"), "end": end.strftime("%Y-%m-%dT%H:%M"),
                    "organizer": "", "note": (ev.get("untrusted_text") or {}).get("location", "")})
    return {"ok": True, "events": out}


# ---------- commands ------------------------------------------------------------

def _tz() -> str:
    if os.environ.get("JARBAS_TZ"):
        return os.environ["JARBAS_TZ"]
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from _common import CONFIG  # noqa: PLC0415
        return CONFIG["timezone"]
    except Exception:  # noqa: BLE001
        return "UTC"


def fetch_today(client: Client, tz: str) -> dict:
    tasks, cursor = [], None
    for _ in range(MAX_PAGES):
        args = {"view": "today", "timezone": tz, "limit": PAGE}
        if cursor:
            args["cursor"] = cursor
        page = client.call("list_tasks", **args)
        tasks += page.get("tasks", [])
        cursor = page.get("next_cursor")
        if not cursor:
            break
    focus = client.call("today_summary", timezone=tz).get("focus") or []
    return {"results": [normalise_task(t, focus) for t in tasks]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("today")
    sub.add_parser("projects")
    ev = sub.add_parser("events")
    ev.add_argument("--date")
    ev.add_argument("--days", type=int, default=1)
    args = ap.parse_args(argv)

    try:
        client = Client()
        tz = _tz()
        if args.cmd == "today":
            out = fetch_today(client, tz)
        elif args.cmd == "projects":
            out = normalise_projects(client.call("list_projects").get("projects", []))
        else:
            start = date.fromisoformat(args.date) if args.date else datetime.now(ZoneInfo(tz)).date()
            end = start + timedelta(days=max(args.days, 1) - 1)
            doc = client.call("list_calendar_events", **{"from": start.isoformat(), "to": end.isoformat()})
            out = to_outlook_contract(doc.get("events", []), start, end, tz)
    except OpenTodoError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
