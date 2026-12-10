# Task backends

The jarbas scripts read tasks and the calendar through one backend, chosen by `backend` in the config (or `JARBAS_BACKEND` in the environment). Everything the scripts print is the same for both.

| `backend` | Tasks | Calendar | Writes |
|---|---|---|---|
| `opentodo` (default) | `scripts/opentodo.py today` / `projects`, which call the OpenTodo MCP server over HTTP and print the Todoist JSON shape | `scripts/opentodo.py events`: connected Google calendars plus ICS feeds (the work Outlook/Teams feed). No `gws`. | The OpenTodo MCP tools in the table below |
| `todoist` (legacy) | `td today --json --full --all`, `td project list --json` | Every Google Calendar through `gws` | `td` commands, as written in `SKILL.md` and the mode guides |

`opentodo.py` finds the server in `$OPENTODO_URL` + `$OPENTODO_TOKEN`, else the `opentodo` entry of `~/.kiro/settings/mcp.json`, else of `~/.config/opencode/opencode.json`. It only reads and never prints the token. `opentodo.py events --date YYYY-MM-DD` prints the OpenTodo calendar in the `outlook.json` contract; `busy_map.py` turns it into the busy map, so `gather.py` and Replan now never call `gws` on this backend.

## Reading the legacy guides with `opentodo`

The guides now call the OpenTodo tools directly. This table maps each old `td` command to its OpenTodo equivalent, so an older instruction, an overlay written for Todoist, or a saved run can still be followed on OpenTodo. The rules around the command do not change.

| Guide says | With `opentodo` |
|---|---|
| `td settings view --json` | Not needed: use `timezone` from the config. Pass it as `timezone` to every tool. |
| `td today --json --full --all` | `scripts/opentodo.py today`, or `list_tasks` with `view: "today"` and `today_summary`. |
| `td completed list --since A --until B` | `list_tasks` with `completed_after: A` and `completed_before: B`. `completed_before` is exclusive, like `--until`. |
| `td task reschedule id:X <date>T<time>` | `schedule_tasks` with `ids: [X]` and `due: {date, time}`. It keeps the recurrence. |
| `td task update id:X --duration 45m` | `update_tasks` with `estimate_minutes: 45`. |
| `td task update id:X --due "every weekday at 17:30"` | `update_tasks` with `recurrence: "every weekday"`, then `schedule_tasks` with `time: "17:30"`. |
| `td task add ... --labels a --duration 30m` | `create_tasks` with `project_id`, `priority`, `labels`, `due`, `estimate_minutes`, `description`. Look up `project_id` with `list_projects`. |
| `td task view id:X --json --full` | `get_task`. Check `task.due`, `task.estimate_minutes`, `task.recurrence`, `task.priority`, `task.labels`. |
| `td task update id:X --labels ...` | `update_tasks` with `labels`. It replaces the whole list, so send the labels the task already has. |
| `dayOrder` write (`DAY-ORDER.md`) | `set_today_focus` with the task ids in the wanted order. The scripts read it back as `dayOrder`. Due times stay as they are. |

## Differences to keep in mind

- Priority: OpenTodo 1 is the highest, 4 the default. The adapter converts it, so the scripts and `p1`/`p4` in the guides keep their meaning. When you write a priority through `create_tasks` or `update_tasks`, send the UI number: `p1` is `1`.
- A task with no project is in the Inbox. The adapter names it `Inbox`.
- A duration is `estimate_minutes`. A task without one counts as 30 minutes for overlap checks, exactly as before.
- The OpenTodo calendar has no organiser or attendee list and no declined state. Events marked free and all-day events are left out, and events titled like a focus block (`focus_title_regex`) become `focus_blocks`, not busy time. Times are converted to the configured timezone.
- If the calendar read fails, `busy_map.py` returns `ok:false` with `error:opentodo_calendar_failed`. Plan without meetings and say so; there is no `gws` fallback.
- OpenTodo has a native Today limit. The plan still uses `daily_limit` from the config.
