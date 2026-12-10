# Today Order

Use for visual Today order. This changes today's focus order (`set_today_focus`), not task due times.

## 1. Prepare a safe order

Read fresh state:

```bash
python3 <skill>/scripts/opentodo.py today
```

or call `list_tasks` with `view: "today"` and `timezone`. The order the app shows is today's focus, written with `set_today_focus` and read back by the scripts as `dayOrder`. It holds **up to 3 open tasks**; Bento places them by estimate. Completed tasks are left out.

Recurring tasks need no special handling: `set_today_focus` records order only and never moves a recurrence. The plan-day control task is excluded from the order.

**Complete when:** every task the user wants ordered has a unique position, and tasks left out are accounted for.

## 2. Write the order

```text
set_today_focus { ids: ["TASK_A", "TASK_B", "TASK_C"] }
```

The list replaces today's focus as a whole. Send the ids in the wanted order; send `[]` to clear it.

## 3. Verify order

```bash
python3 <skill>/scripts/opentodo.py today
```

or read back `today_summary` and compare its `focus` list, in order, with the target.

**Complete when:** the re-read focus list matches the target for every written task.

## 4. Report

Report the verified final order and state:

```text
Task due times were unchanged.
```
