# Vikunja Alfred Workflow

Manage, search, reschedule, and create [Vikunja](https://vikunja.io) tasks directly from Alfred with instant response times, zero-latency caching, and natural language date/time parsing.

> [!NOTE]
> **Disclaimer**: This workflow is vibecoded with AI assistance.

![Vikunja Alfred Workflow](icon.png)

---

## Features

- **Blazing Fast**: Instant local disk caching with background revalidation. Keystrokes filter in Alfred's native memory.
- **Global Hotkey**: Press `⌃R` (Control+R) anywhere in macOS to jump directly to your tasks.
- **Flexible Agenda Views**: Switch instantly between dynamic ranges (`v today`, `v week`, `v 7d`, `v 8d`, `v 2w`, `v 3m`, `v 1y`).
- **Global Search**: Type `v <search>` to search across all open tasks and labels across all projects.
- **Batch Actions**: Add tasks to Alfred's buffer with `⌥↑` / `⌥↓`, like files, then press `→` to complete, snooze, reschedule, move or open them all at once.
- **Natural Language Rescheduling**: Press `⌥↩` (Option+Enter) on any task to reschedule with expressions like `in 9 hours`, `5pm`, `tomorrow 9am`, `friday 2pm`, `weekend`, or `+3d`, or any custom date: `dec 3 5pm`, `3/12`, `2026-12-03 14:00`, `the 20th`, `next month`, `eom`.
- **Smart Fallback Quick-Create**: If a search yields no matches, press `↩` to immediately create the task in your default project.
- **Rich Task Inspection**: Press `⌘C` to copy detailed task information (due date, recurrence, priority, labels, project, URL) or `⌘L` to view in Large Type.
- **Zero Dependencies**: Pure Python 3 using standard library modules.

---

## Installation & Setup

1. **Download Workflow**:
   Download the latest `Vikunja.alfredworkflow` from the [Releases](https://github.com/kzssc/alfred-vikunja/releases) page and double-click to install in Alfred 5 or Alfred 6.

2. **Generate API Token in Vikunja**:
   - In Vikunja, navigate to **Settings > API Tokens**.
   - Create a token with read/write permissions for **Tasks**, **Projects**, and **User Settings**.

3. **Configure in Alfred**:
   - Open **Alfred Preferences > Workflows > Vikunja**.
   - In the **Workflow Configuration** panel, set:
     - `VIKUNJA_URL`: Your Vikunja instance URL (e.g. `https://vikunja.example.com` or `vikunja.example.com`).
     - `VIKUNJA_API_TOKEN`: The API token generated above.
     - `VIKUNJA_RANGE`: Default agenda view (`today`, `week`, `7d`, `8d`, `2w`, `3m`, `1y`, or `all`; default: `today`).
     - `VIKUNJA_DEFAULT_PROJECT`: *(Optional)* Default project title or ID for quick-add (`vadd`). If omitted, uses your Vikunja default project.
     - `VIKUNJA_AUTOFILE`: *(Optional)* Auto-filing rules, one per line: `word, word => Project`. A new task whose title or notes contains any of the words (case-insensitive, so URL fragments like `example.com/docs` work) goes to that project. The first matching rule wins; an explicit `/project` tag beats it, and it beats the default project. The project name matches fuzzily like `/project` tags. Example:
       ```
       invoice, receipt, example.com/docs => Finance
       ```
     - `VIKUNJA_CACHE_TTL`: Cache duration in seconds (default: `60`).

---

## Usage & Commands

### `v` — View, Search & Quick-Create Tasks

- **Browse Agenda**:
  - `v` — View tasks in your configured range (plus overdue).
  - `v today` — Tasks due today.
  - `v week` — Tasks due this week (through Sunday).
  - `v 8d` / `v 14d` — Tasks due in the next 8 or 14 days.
  - `v 2w` / `v 3w` — Tasks due in the next 2 or 3 weeks.
  - `v 3m` / `v 6m` — Tasks due in the next 3 or 6 months.
  - `v 1y` — Tasks due in the next year.
  - Tasks are listed in three groups: due today through the next 3 days, then overdue, then everything due later (and tasks without a due date). Each group is in due-date order, and Alfred's usage learning is turned off so the order stays put.

- **Search All Tasks**:
  - `v <search>` — Search all open tasks across all projects (e.g. `v dishwasher`, `v taxes`).
  - `v 2w <search>` — Search restricted to tasks due in the next 2 weeks.
  - Results are ranked: titles that start with your search first, then titles with a word starting with it (`gar` → "Charge Garmin"), then matches inside a word ("Re**gar**ding"), then label matches. Ties keep the grouped due-date order.

- **Browse a Project**:
  - `v /groc` (or `v @groc`) as the first word opens that project's open tasks right in the `v` list. Project names match fuzzily like quick-create tags. If several projects fit (`v /g`) or you type just `v /`, you get a project list instead; `↩` or `⇥` opens the highlighted one.
  - All the task actions below work here (`⌥↩` reschedule, `⌘↩` complete, `⌃↩`/`⇧↩` snooze, buffer).
  - Type after the project to filter its tasks, or to create a task in it: `v /groc Buy milk 14d` creates "Buy milk" in that project, due in 14 days. Repeats (`every week`) and notes (`-- ...`) work as in quick-create.

- **Actions on Highlighted Task**:
  - `↩` (Enter): Open task in browser (also opens any URL in the title).
  - `⌘↩` (Cmd+Enter): Mark task as complete. For a repeating task, the notification shows when it's next due.
  - `⌥↩` (Option+Enter): Reschedule task.
  - `⌃↩` (Control+Enter): Snooze 1 day. `⇧↩` (Shift+Enter): Snooze 1 week. The new due date is that many days after the current due date, or after today if the task is overdue or has no due date. It keeps the task's time of day (18:00 when it had none).
  - `⌘C`: Copy full task details.
  - `⌘L`: View full task details in Large Type.
  - Descriptions are shown as plain text: line breaks are kept, links become `text (URL)`, and other formatting is dropped.

- **Batch Actions (Alfred's File Buffer)**:
  - Task rows behave like files for Alfred's buffer: `⌥↓` adds the highlighted task and moves down, `⌥↑` adds it and moves up, `⌥←` removes the last one added. This works in `v` and `vproject`, and you can mix tasks from different searches.
  - Press `→` to open the actions for everything in the buffer and pick **Vikunja: Complete tasks**, **Snooze tasks 1 day**, **Snooze tasks 1 week**, **Reschedule tasks…** (pick one date for all), **Move tasks to project…** (pick a project, or list, for all) or **Open tasks** (also opens any URLs in their titles). These actions only appear for Vikunja tasks, not for ordinary files.
  - They also work on a single task without the buffer: highlight it and invoke Universal Actions.
  - A batch complete, snooze, reschedule or move can be undone in one go from the Undo row. If some tasks fail, the notification lists them and the rest still go through.
  - Needs Alfred's buffer turned on (Alfred Preferences > Features > File Search > Buffer). Behind the scenes, each task row points to a small `<id>.vikunjatask` file in the workflow's cache folder; Quick Look on a task shows its Vikunja page.

- **Undo**:
  - After you complete, snooze, reschedule or move a task, an "Undo" row appears at the top of `v` for 15 minutes. `↩` restores the task's previous due, start and end dates, reminders and done state, including a repeating task that moved to its next date. Undoing a move returns each task to its previous project. `⌥↩` dismisses the row and keeps the change. Only the most recent action can be undone.

- **Fallback Quick-Create**:
  - If no tasks match your search query, press `↩` on the fallback item to create the task immediately.
  - Add `@ProjectName` (or `/ProjectName`) anywhere in the query to create the task in that project instead of your default (e.g. `v Buy milk @Groceries` or `v Buy milk /Groceries`). Matching is fuzzy: `/towatch` finds "To Watch" (see `vadd` below for the rules).
  - Add a trailing date/time expression to set the due date on creation (e.g. `v Buy milk tomorrow`, `v Call dentist next friday 2pm`). It's stripped from the title automatically.
  - Give a time window instead of a single time to set a duration: `v Groceries /groc tomorrow 10-12` is due tomorrow 10:00, with start 10:00 and end 12:00. Also `fri 9am-1pm`, `2pm to 4pm`, `2-4pm` / `2pm-4` (both 14:00-16:00), `10am-2` (10:00-14:00), `10:30-12`, `22-1` (ends after midnight). Bare hours are 24-hour; when only one side has am/pm, the other side follows it. A window with no date in front needs a `:` or am/pm (`14:00-15:30`), so titles like `Read chapters 1-2` aren't touched. Task rows show the end time: `Tomorrow 10:00–12:00`.
  - Press `⌘↩` on the create item to create the task and open it in your browser, for tasks you want to flesh out.
  - Add notes after a standalone `--` (e.g. `v Call dentist friday -- ask about the invoice`). Everything after it becomes the task description. Tags, dates and repeats are read only from the part before `--`.
  - Pasting several lines works too: the first line becomes the title and the rest the description. A trailing `/project`, date or `every ...` after the pasted text still applies to the task. Titles are capped at 1000 characters; any excess moves to the description.

---

### `vadd <title>` — Quick Add Task

Creates a new task in your default project.

- Add `@ProjectName` (or `/ProjectName`) anywhere in the title to create the task in that project instead (e.g. `vadd Buy milk @Groceries` or `vadd Buy milk /Groceries`). The tag is stripped from the title and fuzzy-matched against your project titles, ignoring case, spaces and punctuation, so `/towatch` or `/to-watch` finds "To Watch". The best match wins in this order: exact, starts with, contains, close spelling. Tags cannot contain spaces. If two projects tie in the best tier, nothing is created and the error lists the candidates.
- Add notes after a standalone `--` to set the task description (e.g. `vadd Buy milk -- oat, not soy`). Tags, dates and repeats are read only from the part before `--`, so `@names` or dates in the notes stay as written.
- Add a trailing date/time expression to set a due date (e.g. `vadd Buy milk tomorrow`, `vadd Call dentist next friday 2pm`). It's stripped from the title and parsed with the same rules as `vdue` (see below).
- If Vikunja is unreachable, the task is saved locally and shown at the top of the `v` list as "Retry unsent task" (`↩` retries, `⌥` discards), so you don't have to retype it. Once Vikunja is reachable again, a macOS notification tells you how many unsent tasks are waiting (at most once every 30 minutes). Nothing is retried automatically, because a request that timed out may still have reached the server and would then create a duplicate.
- Add a trailing repeat to make the task recur: `every wednesday`, `every 3 days`, `every 2 weeks`, `every other week`, `every month`, `every year`, optionally with a time (`every monday 9am`, `every 3 days at 5pm`). `every <weekday>` is first due on the next such day; `every N <unit>` is first due N units from now; the time defaults to 18:00. An explicit date before it (`Pay rent 1 dec every month`) sets the first due date. By default Vikunja repeats from the due date, so a Wednesday task stays on Wednesdays; in the `v` dialogue, a second row ("repeat after completion") counts the next due date from when you complete the task instead (`vadd` always repeats from the due date). `every month` uses Vikunja's calendar-month repeat; `every N months` (N > 1) is N × 30 days.

---

### `vdue` — Reschedule Tasks (Standalone)

Searches across all open tasks to pick one and assign a new due date or time:
- Quick presets: `In 1 hour`, `In 3 hours`, `Tonight (20:00)`, `Tomorrow (18:00)`, `This weekend`, `Next week`, `Clear due date`.
- Relative times: `in 9 hours`, `9h`, `in 30 mins`, `in 2h 30m`, `+9h`.
- Specific times today: `5pm`, `17:30`, `noon`, `tonight`.
- 12-hour times can be written `5pm`, `5 pm`, `5p`, `5 p.m.`, `5:30pm` or `5.30 pm`, anywhere a time is accepted.
- Day + time combinations: `tomorrow 9am`, `tomorrow 15:30`, `friday 2pm`.
- Relative dates: `+3d`, `tomorrow`, `friday`, `weekend`.
- Explicit dates: `2026-09-01 15:30`, `2026-09-01`, `01/12` (day/month; falls back to month/day when invalid, e.g. `12/25`), `dec` / `december` (1st of the month).
- Clear date: `none`, `clear`, `no date`.

---

### `vproject` (or `vlist`) — Browse Projects & Saved Filters

Lists your projects and saved filters (`vlist` is the same thing, from when Vikunja called projects "lists"):
- `↩` on a project or filter lists its open tasks. Type to filter them; `↩` opens, `⌘↩` completes, `⌥↩` reschedules, `⌃↩`/`⇧↩` snooze.
- In a project, typing something that isn't a task offers to create it there, with the same date, repeat and `-- notes` rules as quick-create (e.g. `Buy milk 14d`).
- `⌘↩` on a project sets it as your Vikunja account's default project for new tasks (marked "(default)").

---

## Requirements

- macOS with Alfred 5 or Alfred 6 (Powerpack).
- Python 3 (`/usr/bin/env python3`).
- Zero external Python dependencies.

---

## Acknowledgements

Natural-language date parsing (`aug 21`, `on friday`, `next thursday at 15.30`, etc.) was refined against the input formats documented by [surrealroad/alfred-reminders](https://github.com/surrealroad/alfred-reminders), a fellow Alfred workflow for Apple Reminders.

---

## License

MIT License. See [LICENSE](LICENSE) for details.
