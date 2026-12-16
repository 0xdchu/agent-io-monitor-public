---
status: shipped (PR #1)   # draft → approved → planned → building → verified → shipped (PR #n)
---
# Monitor AI agents' disk writes and alert early
Plane AIM-1. Owner request 2026-12-15, after Antigravity (Dec 2026) and Codex (Jun 2026) were found wearing out SSDs with runaway writes, and a measurement here showed one Claude Code session writing 12 GB in 23.5 hours.

## Problem
Several AI coding agents run side by side on this machine, often unattended. A write bug in any of them (full log rewrites, TRACE logging into SQLite) can burn terabytes of SSD endurance for weeks before anyone notices, because nothing on the machine says which program writes how much.

## Outcome
1. Every 60 seconds the monitor attributes the bytes written to storage (the kernel's per-thread `write_bytes` counters, not write calls that never reach the disk) to each running agent session and records them. A session is one running agent process (a restarted agent is a new session) plus every process it started; a process stays in its session until it exits, even if it detaches. On a scripted fake process tree the attributed totals match the expected bytes exactly for every thread seen at two samples, and no byte is ever counted twice: a dead child's or a nested agent's bytes never show up again in another session. Bytes from threads or processes that live less than one sample, what a thread writes after its last sample, a process's writes in the sample where it exec()s, and a background process whose parent and session leader both exited before any sample saw them (or whose session holds more than one agent's processes) are not counted (owner decision 2026-12-15, after three reviews found double counts in the alternative). Known limit accepted by the owner (2026-12-15): with ASLR off, for the machine or for one process (`setarch -R`), an exec from a non-main thread can be counted twice.
2. When one agent session averages at least 2 GB/hour over the last 15 minutes (a session needs 15 minutes of samples before it can trigger), the owner gets one Telegram message in the CoS topic within 2 minutes of the first sample that shows it, naming the agent, its pid, working folder, the rate, how much of it came from the agent itself versus the processes it started, and the files those processes hold open for writing. While the condition holds, the same alert repeats at most every 6 hours, counted from the last message that was sent.
3. When the bytes attributed to all agents in one local calendar day (from the log, so a monitor restart does not reset it) pass 50 GB, the owner gets one Telegram message that day.
4. A failed Telegram send is logged as an attempt and retried on the next sample while the condition holds; it never stops monitoring.
5. A local log keeps one line per sample with per-session bytes, plus each alert, for 30 days; a `report` command prints per-agent totals for a given day (`YYYY-MM-DD`, today by default) and their share of the bytes the system disk recorded as written over the same samples.
6. A `once` command measures for a given number of seconds (10 by default) and prints a per-session table, so anyone can check the machine by hand.
7. It runs as a systemd user service that starts at login, restarts on failure, and uses under 50 MB of memory and under 1% of one CPU core on average.

## Constraints
- Python 3 standard library only; Linux `/proc` and `/sys` only; no root.
- Read-only toward agents: never signals, kills, throttles or changes them.
- Sends through the existing CoS Telegram sender (`~/.local/bin/cos-tg-send`); no new bot, no token in this repo.
- Its own disk writes stay under 20 MB a day.

## Coverage
- Who: the owner (reads alerts and reports); the agents it watches (claude, codex, agy and the Antigravity app, gemini, opencode, cursor-agent, hermes); the CoS Telegram sender; systemd (user session).
- Trigger: the service starts at login and samples every 60 seconds; `once` and `report` are run by hand.
- Main path: sample counters, attribute deltas to agent sessions, append the log line, evaluate the two alert rules, send what is due.
- Branches and failures:
  - A process exits between samples, or a pid is reused by a new process: nothing is counted twice; what it wrote since its last sample is not counted.
  - An agent starts another agent (codex run from claude): each is its own session; the inner one's bytes are not credited to the outer when it exits.
  - A process the monitor cannot read (another user's, a zombie, a setuid program, already gone): skipped without error; a thread whose counter is hidden for a while is counted from its last seen value when it shows again.
  - Telegram send fails or the sender is missing: logged, retried next sample.
  - The monitor restarts: bytes written while it was down are not counted, and nothing written before the restart shows up as a burst.
  - The log folder is unwritable or the disk is full: the error is printed to the journal and sampling continues.
- Business rules: one session triggers at most one alert per 6 hours; the daily total alert fires at most once per local day; thresholds and the agent list are settings with the defaults above, and changing a default is an owner decision.
- Data and states: per-sample records (time, session, agent name, pid, bytes from the agent itself, bytes from its processes, disk total), alert attempts (rule, session, rate, sent or failed), kept 30 days in the monitor's own state folder.
- Security and privacy: reads only the owner's own processes; never records command-line arguments (they can hold secrets), only program name, pid, working folder and open file paths; the Telegram token stays in the CoS sender; it talks to no host itself.
- UI states: CLI only. `once` prints a table and exits 0; `report` prints totals, or "no data for <day>" and exits 1; bad arguments exit 2 with usage. Alerts are plain Vietnamese text in Telegram.
- Limits: sample every 60 s; alert window 15 min; threshold 2 GB/h per session (500 MB in 15 min); daily total 50 GB for all agents; reminder 6 h; log kept 30 days; own memory under 50 MB, CPU under 1%, own writes under 20 MB/day.

Flow: not needed: one linear loop with two independent threshold checks; the branches are listed under Coverage and covered by unit tests.
Usability: not needed: a command-line service and Telegram text, no screen.

## Out of scope
- Stopping or throttling an agent that writes too much.
- Watching processes other than the listed agents and their descendants (the VM, browsers, system services); the disk total is shown only for context.
- Measuring physical NAND wear or reading SMART data (needs root).
- macOS and Windows.
- A dashboard or web page.

## Open questions
None.
