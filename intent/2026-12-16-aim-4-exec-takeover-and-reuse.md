---
status: shipped (PR #4)   # draft → approved → planned → building → verified → shipped (PR #n)
---
# AIM-3 follow-ups: agents that take over a session by exec, the id an agent was started in, reuse inside one listing
Plane AIM-4. The AIM-3 code review (fresh hard-reviewer, PASS at cd08973, recheck PASS at f1ae1f3) left six MINORs; owner rule: merge on PASS, file the MINORs left over; owner 2026-12-16: "to 4". The parent intents are `2026-12-15-agent-write-monitor.md`, `2026-12-15-aim-2-review-followups.md` and `2026-12-16-aim-3-session-history.md`; thresholds, the agent list, the log format, the alert text and the state file format do not change.

## Problem
Each of these still credits writes to the wrong agent in a probe, or lets a mutant of the code survive the tests:
- A process left uncounted can be adopted later. When the leader of its session id `exec`s into an agent, that agent gets the writes of processes that were already running before the exec. Probe: 2000 MB credited to codex; on 150,000 fuzz seeds, 31 process-samples.
- An agent's starting session id is read from its parent's id at each sample, not as it was when the agent started. When the parent later moves to a new session id, that new id is wrongly marked as holding the agent.
- A session id can be freed and handed out again while one listing of processes is running (about 40 ms). If an old member of it was listed before the reuse, the id still counts as held at both samples. Probe: 2000 MB credited to claude.
- When the pid counter cannot be read after a listing, that sample gets no pid range. A session id reused in that interval then goes unnoticed. Probe: 3001 MB credited to claude.
- No reuse test lists the new leader with the same pid and a new start time, so a check keyed by pid alone would pass.

## Outcome
1. **Exec takeover.** When the leader of a session id was seen as a non-agent at some sample and is later seen as an agent (it `exec`ed into one), a process joins that agent through the id only if the monitor first saw the process at a later sample than the one where it first saw the leader as the agent.
   - A process first seen earlier, or in that same sample (the order cannot be told), does not join.
   - A leader first seen already as an agent changes nothing.
   - Example: an uncounted shell 170 leads id 170, leaves a detached process 180, and then `exec`s codex. 180 is counted for no agent.
2. **Starting session id.** An agent counts as having been in the session id its parent had at the sample where the monitor first saw the agent, not the id the parent moves to at later samples.
   - Example: codex starts a nested codex in claude's shell session S, and later calls `setsid()` into a new id N. S is mixed; N is not marked as holding the nested agent.
3. **Reuse within one listing.** An id in the pid range that is freed and handed out again during a listing is treated as possibly reused, even when an old member of it was listed before it was freed. The held-at-both-samples rule counts a process only when it is checked again after the listing ends and still has the same start time and session id.
4. **Counter read fails.** When the pid counter cannot be read after a listing (but could be read before an earlier one), every live session id not held at both samples is treated as possibly reused in that sample, and the next sample's range still covers the interval.
5. **New leader test.** A test lists a reused id's new leader, with the same pid and a new start time, and fails if the held check matches by pid alone.
6. **README.** README Limits names the two cases that stay uncounted or unchecked:
   - An agent first seen after the process that started it has exited, whose daemon then joins the outer agent (accepted: the starting id is unknown).
   - More than `pid_max` (4,194,304) pids handed out between two samples (hypothetical).

## Constraints
- Python 3 standard library only; no new dependency; read-only toward agents.
- No new stored data.

## Coverage
- Who: the owner (reads alerts); the monitor service.
- Trigger: each 60 s sample.
- Main path: read the pid counter, list processes, read the counter again, re-check the processes that hold ids in the range, attribute, save, evaluate.
- Branches and failures:
  - Leader seen as a non-agent, then as an agent (exec): processes already running stay out of it; processes started after the sample where it is first seen as the agent join it as before (Outcome 1).
  - Leader first seen already as an agent: no change from today (an agent's whole session id starts with it).
  - Agent whose parent moves to a new id after the agent was first seen: the new id is not marked (Outcome 2).
  - Agent first seen with its parent gone: no starting id is recorded (README limit).
  - A process that held the id at both samples exits during the listing, or is gone when re-checked: the id counts as possibly reused (Outcome 3).
  - The re-check cannot read a process (gone, hidden): the id counts as possibly reused.
  - Counter read fails after a listing: ids not held at both samples count as possibly reused in that sample; the next range covers the interval (Outcome 4).
  - The counter cannot be read at all: no range, as today, with the one warning AIM-3 logs.
- Business rules: when unsure, a process joins no agent session (a missed write is preferred to a write credited to the wrong agent), as in AIM-2 and AIM-3.
- Data and states: nothing new is saved; `sessions.json` keeps its AIM-3 format.
- Security and privacy: unchanged; no command line is read into logs or messages; the re-check reads only process ids, start times and session ids.
- UI states: N/A: no screen; CLI output and alert text unchanged.
- Limits:
  - On this machine, with about 850 processes, attribution, the re-check and saving the state must stay under 5 ms per sample (median of 100 samples).
  - The re-check reads at most the processes that hold an id in the range with a leader record.

Flow: not needed: rules inside the existing sampling loop; each branch above is a unit test case.
Usability: not needed: no screen; the only visible change is README lines.

## Out of scope
- Quadratic join time when thousands of detached jobs are first seen in one sample (AIM-2 review MINOR 5, hypothetical).
- Remembering which process belongs to which session across a restart (AIM-3 out of scope).
- The accepted limits of the parent intents (short-lived processes, ASLR off).

## Open questions
None.
