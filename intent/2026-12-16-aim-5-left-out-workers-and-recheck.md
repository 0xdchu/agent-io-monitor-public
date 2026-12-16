---
status: shipped (PR #5)   # draft → approved → planned → building → verified → shipped (PR #n)
---
# AIM-4 follow-ups: workers of a left-out process, a leader gone before its re-check, parentage across pid reuse
Plane AIM-5. The AIM-4 code review recheck (hard-reviewer, PASS at fd8adc6) left three MINORs; owner rule: merge on PASS, file the MINORs left over; owner 2026-12-16: "intent 5". The parent intents are `2026-12-15-agent-write-monitor.md`, `2026-12-15-aim-2-review-followups.md`, `2026-12-16-aim-3-session-history.md` and `2026-12-16-aim-4-exec-takeover-and-reuse.md`; thresholds, the agent list, the log format, the alert text and the state file format do not change.

## Problem
Two of these credit writes to the wrong agent in a probe; one loses writes that main counted:
- **A worker of a left-out process joins the agent.** When a session id's leader `exec`s into an agent, a detached process already in that id is left out (AIM-4). Its own workers are left out only while it is alive and in the same id:
  - Left-out daemon 180 forks 200 and exits; 200 then joins codex. Probe: 2000 MB credited to codex.
  - 180 starts a worker through a short-lived shell; the worker is first seen with no parent and joins at once.
  - Fuzz: 111 process-samples in 60,000 seeds.
- **A leader gone before its re-check is lost.** The leader of a session id among the pids handed out since the last sample, which exits between its listing and the re-check (about 50 ms per sample), is never recorded as that id's leader. Its background processes that show up there later are then not counted, where main counted them. Fuzz: 866 process-samples in 60,000 seeds.
- **Parentage across pid reuse.** When a member is listed, exits, and its pid is handed out again during the same listing, a new process whose parent pid is that pid joins the member's agent, because a child is matched to its parent by pid alone. Probe: 2000 MB credited to claude. This is on main already, with the same odds as the AIM-4 reuse-within-one-listing case.

## Outcome
1. **A takeover that leaves a process out closes the id.**
   - Rule: when a process is seen to have `exec`ed into an agent, each session id led by that agent's session (its own, or a child shell's) that holds a process left out by the takeover (one that does not join the agent by descent or as an existing member) is closed: no new process joins that agent through the id afterwards. This holds for as long as the id is alive, as for a mixed id. Processes already in the agent's session stay in it, and writes already credited stay credited.
   - Example: 180 forks 200 and exits, or starts a worker through a short-lived shell. Neither 200 nor the worker is counted for codex.
   - Probe: 0 MB credited to codex. A seeded fuzz test (the reviewer's model of samples, takeovers and orphans; 60,000 seeds) credits 0 process-samples to the wrong agent.
   - Behaviour change from AIM-4: in such an id, an orphan the agent itself leaves behind after the takeover is no longer counted either. The agent's direct children, and their descendants, are still counted.
   - A takeover in an id that holds no left-out process changes nothing: later orphans join as today.
2. **A leader gone before its re-check, in an id still held.** The rule for recording such a leader as the id's leader:
   - It is recorded when another process of that id, started before the listing began, still holds the id at the re-check. Such a process proves the id was not freed during the listing.
   - It is not recorded when no such process exists, as today.
   - Probes:
     - A leader that exits before its re-check, leaving a listed orphan started before the listing, is recorded. A background process that shows up there later is counted.
     - The AIM-4 reuse probes still credit 0 MB to the wrong agent.
3. **Parentage across pid reuse.** A process does not join a member through its parent pid in a sample when all three hold:
   - that pid is among the pids handed out since the last sample;
   - the listed parent is gone at the re-check;
   - the process was not seen at an earlier sample.

   In that sample it joins no agent at all, not through its session id either, and the listed parent's agent session counts as having been in that id (so an id another agent leads becomes mixed). At the next sample it is matched again, against the parent it then has.
   - A process also never joins through a listed parent that started after it: a real parent always starts first.
   - Probe: 0 MB credited to claude.
   - A real child of a member that exits in that moment is counted from the next sample on, if it joins then.
4. **Tests.**
   - Each probe above is a unit test that fails on main as of 7d69645 (AIM-4 merged).
   - The AIM-2 to AIM-4 tests still pass.
5. **README.** README Limits drops the two lines that Outcomes 1 and 2 make untrue. It names what stays:
   - an orphan the agent itself leaves in a closed id is not counted;
   - a child of a member whose parent pid was handed out again and whose parent exits in the moment of the re-check counts only from the next sample;
   - a leader that exits before its re-check with no process of the id started before the listing is not recorded.

6. **Tests leave no temporary folder.** Every temporary folder a test makes is removed when the test ends. A test fails when a test file makes one some other way. Found 2026-12-16: about 65,000 folders left by the test runs, mutation runs included, used every inode of the `/tmp` tmpfs (1,048,576), and nothing could write there; the owner had them removed.

## Constraints
- Python 3 standard library only; no new dependency; read-only toward agents.
- `sessions.json` keeps its AIM-3 format; the only new content is the agent sessions Outcome 3 counts as having been in an id.

## Coverage
- Who: the owner (reads alerts); the monitor service.
- Trigger: each 60 s sample.
- Main path: unchanged in order: read the pid counter, list processes, read the counter again, re-check, attribute, save, evaluate.
- Branches and failures:
  - Takeover with a left-out process in the id: the id is closed to joins (Outcome 1). This includes a left-out process first seen in the takeover sample.
  - Takeover with no left-out process: joins as today.
  - Agent replaced by another agent through `exec`: the id is already mixed (both agents have been in it), as today.
  - The left-out process exits later: the id stays closed while it lives.
  - Leader in the range gone at the re-check:
    - with a holder that started before the listing: recorded (Outcome 2);
    - with no such holder: not recorded.
  - A holder whose start time (the kernel's, in clock ticks) is the same tick as the listing began counts as not started before it (order unknown).
  - Parent pid in the range, parent gone at the re-check, child new: no join through that parent this sample (Outcome 3).
  - The same case with a child seen at an earlier sample: it keeps the membership it has.
  - Parent pid in the range, new child, both started in the same clock tick after the listing began: not matched this sample (order unknown, as for holders).
  - No re-check available (counter unreadable): as AIM-4.
  - Service restart: closed ids are forgotten, like AIM-4 takeovers (no new stored data). README says so.
- Business rules: when unsure, a process joins no agent session (a missed write is preferred to a write credited to the wrong agent), as in AIM-2 to AIM-4.
- Data and states: no new kind of data is saved; Outcome 3 may add an agent session to an id's history in `sessions.json` (same format), which keeps that id mixed after a restart.
- Security and privacy: unchanged; no command line is read into logs or messages.
- UI states: N/A: no screen; CLI output and alert text unchanged.
- Limits:
  - On this machine, with about 850 processes: attribution, the re-check and saving the state stay under 5 ms per sample (median of 100 samples), measured once and recorded in the plan's Result, as in AIM-3 and AIM-4.

Flow: not needed: rules inside the existing sampling loop; each branch above is a unit test case.
Usability: not needed: no screen; the only visible change is README lines.

## Out of scope
- Quadratic join time when thousands of detached jobs are first seen in one sample (AIM-2 review MINOR 5, hypothetical).
- Keeping closed ids or takeovers across a service restart (would need a new state format).
- The accepted limits of the parent intents (short-lived processes, ASLR off, an agent first seen after its starter exited, more than `pid_max` pids between two samples).

## Open questions
None.
