---
status: shipped (PR #3)   # draft → approved → planned → building → verified → shipped (PR #n)
---
# AIM-2 follow-ups: session ids remembered over time and across restarts, more hang-prone mounts
Plane AIM-3. The final AIM-2 review (hard-reviewer round 3, PASS at 6581b0e) left eight MINORs; owner decision 2026-12-15: file them in AIM-3; owner 2026-12-16: "intent AIM 3". The parent intents are `2026-12-15-agent-write-monitor.md` and `2026-12-15-aim-2-review-followups.md`; thresholds, the agent list, the log format and the alert text do not change.

## Problem
A background process can still be credited to the wrong agent in three realistic ways, each shown by a probe in the review (2500 to 4000 MB credited to claude):
- a terminal shell that led a session id runs codex, codex leaves a detached process and exits, then the shell `exec`s claude: the two agents were never present together, so the id is not seen as mixed;
- a nested agent starts a daemon through a short-lived child and then moves to its own session, all between two samples: the agent was never seen in the outer session id;
- the service restarts (it does after every merge) and forgets which session ids were mixed.
Hang-prone mount types such as `fuseblk` and `virtiofs` count as local, so a hung one can still use up the 2 s file deadline before local files are checked. One test calls an internal function, and the AIM-2 plan does not record that its task T2 added tests although its contract forbade `tests/**`.

## Outcome
1. A session id counts as mixed once processes of two different agent sessions (an agent session as in the parent intent: one running agent process and the processes it started) have been in it, at the same time or one after the other. The process leading the id counts too: when the leader is an agent, or becomes one by `exec`, that agent's session has been in the id. Example: shell leads id S, runs codex, codex's detached process stays in S after codex exits, shell `exec`s claude; the detached process's writes are counted for no agent.
2. An agent counts as having been in the session id of the process that started it, even when it moves to its own session before any sample sees it there. Example: claude's shell leads id S, starts codex, codex starts a daemon through a child that exits, then codex calls `setsid()`, all between two samples; the daemon's writes are counted for no agent.
3. After a service restart in the same boot (same kernel boot id), the monitor still knows, for each live session id, which agent sessions have been in it, so a session id mixed before the restart stays mixed and Outcomes 1 and 2 hold across the restart. A reboot starts with nothing remembered. A session id that ended and was reused for a new session while the monitor was stopped never makes a process's writes count for an agent session that process does not belong to.
4. A session id that ended and was reused for a new session between two samples never lets a process join the agent session that led the old one.
5. Files on mounts of type `fuseblk`, `virtiofs`, `coda`, `orangefs`, `beegfs`, `ocfs2` or `gfs2` are checked after local files, like files on the network and FUSE types listed today.
6. No test calls an internal function of `procfs`; the mount-order behaviour is tested through the public file-ranking call. The Review log of `intent/2026-12-15-aim-2-review-followups.plan.md` records that T2 added tests although its contract forbade `tests/**`.
7. README Limits says that a restart in the same boot keeps what each session id has held and that a reboot forgets it.

## Constraints
- Python 3 standard library only; no new dependency; read-only toward agents.
- No change to thresholds, the agent list, the log format or the alert text.
- What is remembered across a restart lives only in the monitor's own state folder.

## Coverage
- Who: the owner (reads alerts); the monitor service.
- Trigger: each 60 s sample (Outcomes 1, 2, 4); service start (Outcome 3); each rate alert (Outcome 5).
- Main path: snapshot, attribute with what is known about each session id, evaluate the window, rank the session's files for an alert.
- Branches and failures:
  - Leader of a session id `exec`s into an agent after another agent's process was in that id: the id is mixed (Outcome 1).
  - Nested agent leaves its starter's session id between samples: the id is mixed (Outcome 2).
  - Restart in the same boot: what each session id has held is loaded; ids no longer alive are dropped at the first sample.
  - Reboot: the boot differs from the stored one, nothing is loaded.
  - Stored state missing, unreadable or malformed: start with nothing remembered, log one warning, keep running.
  - Saving the state fails (disk full, permission): log one warning when saving starts to fail and none again until a save succeeds; keep sampling.
  - Session id reused for a new session while the monitor was stopped or between two samples: its processes count for no agent session of the old id (Outcomes 3, 4); they may be left uncounted.
  - A hung `fuseblk` or `virtiofs` mount: local files are checked first; the 2 s deadline holds.
- Business rules:
  - When unsure, a process joins no agent session (a missed write is preferred to a write credited to the wrong agent), as in AIM-2.
  - A mixed session id stays mixed until it disappears.
  - Rates, repeat spacing, the daily limit and the alert text are unchanged.
- Data and states: a state file in `~/.local/state/agent-io-monitor/` with the boot it belongs to and, per live session id, the agent sessions that have been in it; saved so that a restart loses at most the last sample.
- Security and privacy: the state file holds only the boot id, session ids, agent names, pids and start times; never a command line, path, token or chat id; only the owner can read it.
- UI states: N/A: no screen; CLI output and alert text unchanged; warnings go to the service log.
- Limits:
  - On this machine, with about 850 processes, attribution plus saving the state takes under 5 ms per sample (median of 100 samples).
  - The state file stays under 1 MB with 10,000 live session ids.
  - File ranking keeps the AIM-2 limits (5000 files, 16 threads per alert and 64 in all, 2 s).

Flow: not needed: rules inside the existing sampling loop and one state file read at start; each branch above is a unit test case.
Usability: not needed: no screen; the only visible change is a README line.

## Out of scope
- Quadratic join time when thousands of detached jobs are first seen in one sample (review MINOR 5, hypothetical: 3.0 s once, under the 60 s interval): not worth the risk of changing the join loop again.
- Remembering which process belongs to which session, or which member led a session id, across a restart: both are rebuilt from live processes, so a background process whose parent and leader both exited before the restart stays uncounted, as the README already says.
- The accepted limits of the parent intents (short-lived processes, ASLR off).

## Open questions
None.
