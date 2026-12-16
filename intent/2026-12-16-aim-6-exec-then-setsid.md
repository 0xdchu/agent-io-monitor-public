---
status: shipped (PR #6)   # draft → approved → planned → building → verified → shipped (PR #n)
---
# An agent that exec'd and left its session id between two samples; the fuzz model in the repo
Plane AIM-6. Found by the AIM-5 fuzz: the only wrong credits left on the AIM-5 code, and the same on main; owner 2026-12-16: "intent AIM 6". The parent intents are `2026-12-15-agent-write-monitor.md` and the AIM-2 to AIM-5 intents in `intent/`. Thresholds, the agent list, the log format, the alert text and the state file format do not change.

## Problem
- **The id an agent left is not marked.** Between two samples, a process in session id X does three things:
  1. It `exec`s into agent B. X is held by agent A's processes, or the process was itself one of A's.
  2. It leaves a process in X through a short-lived child.
  3. It calls `setsid()` into its own id.

  The monitor never counts X as an id B has been in. Its starting id comes only from B's parent, which is gone or in another id. The leftover then joins A through X.
  - Fuzz, 60,000 seeds: 279 process-samples credited to the wrong agent, in 2 seeds. Main gives the same.
  - Realistic but narrow: an agent started with `exec` plus `setsid` from a background job.
- **The fuzz model lives only in a scratch folder**, which a reboot clears. It found the AIM-5 regression and this case, and nothing in the repo runs it.

## Outcome
1. **The id a process was in before it became an agent.**
   - Rule: when a process seen at one sample in session id X (as a non-agent or as another agent) is seen at the next as an agent, that agent session is added to X's history of agent sessions, as the id an agent was started in is today. An id whose history holds two or more agent sessions is mixed (the AIM-3 state), and no process joins any agent through a mixed id.
   - Example: claude's member 3 in id 2 execs into a second claude (3), leaves 8 in id 2 and moves to id 3. Id 2 is mixed, and 8 is counted for no agent; 3 is counted for itself.
   - Probe: both fuzz seeds (15670, 46636) credit 0 to the wrong agent.
   - Unchanged: an agent first seen as an agent (its starting id is still its parent's), and a process that becomes an agent and stays in its id.
2. **The fuzz model in the repo.**
   - The model of AIM-5 (pid reuse, sessions, exec into agents, processes exiting during a listing) is a script in the repo. It prints the process-samples credited to the wrong agent and those counted for no agent, out of those that belong to one.
   - A unit test runs it on seeds 0 to 299 plus the two probe seeds and fails on any wrong credit, naming up to five failing seeds. It stays under 5 seconds.
   - The model's accepted limits are written in the script's own description. These are:
     - an agent that lived less than one sample;
     - a leader first seen already as an agent;
     - the children of a process that execs;
     - execs during a listing.
3. **Uncounted share, measured.**
   - The plan's Result records the share of owned process-samples counted for no agent, on 60,000 seeds, for main and the branch. It also records how much of the branch's extra share each AIM-5 rule causes: closing a taken-over id, a child unsure of its parent, and a parent that started after its child.
   - Nothing is changed for it here. Any rule worth changing becomes its own ticket.
4. **Tests.** The example in Outcome 1 and the fuzz test are probes: they fail on main (ab647b3). The unchanged cases in Outcome 1 are controls: they pass on main and on the branch. The AIM-2 to AIM-5 tests still pass.
5. **README.** README Limits says that an agent also counts as having been in the session id its process was in before it became that agent.

## Constraints
- Python 3 standard library only; no new dependency; read-only toward agents.
- The state file keeps its format. Outcome 1 may add an agent session to an id's history, as AIM-3's starting id does.

## Coverage
- Who: the owner (reads alerts); the monitor service; whoever runs the tests (the fuzz test).
- Trigger: each 60 s sample; each test run.
- Main path: unchanged in order: read the pid counter, list processes, read the counter again, re-check, attribute, save, evaluate.
- Branches and failures:
  - A process seen as a non-agent in X, then as an agent in X: X already holds it; nothing new.
  - The same process, then as an agent in another id Y: X counts as an id it has been in (Outcome 1).
  - An agent that execs another agent and moves id: the same, for the new agent session.
  - An agent first seen as an agent: its parent's id, as today.
  - X has ended by the time it would be used: forgotten, as the starting id is today (its number may lead an unrelated session later).
  - A service restart between the two samples: the earlier id is unknown, as for takeovers today.
  - Fuzz test failure: the test prints the first seeds that give a wrong credit.
- Business rules: when unsure, a process joins no agent session (a missed write is preferred to a write credited to the wrong agent), as in AIM-2 to AIM-5.
- Data and states: no new kind of data; Outcome 1 may add an agent session to an id's history in `sessions.json` (same format).
- Security and privacy: unchanged; no command line is read into logs or messages. The fuzz model uses no real processes.
- UI states: N/A: no screen; CLI output and alert text unchanged.
- Limits:
  - On this machine, with about 850 processes, attribution and saving the state stay under 5 ms per sample (median of 100 samples), measured once and recorded in the plan's Result.
  - The fuzz unit test runs in under 5 seconds.

Flow: not needed: one rule inside the existing sampling loop and a test script; each branch above is a unit test case.
Usability: not needed: no screen; the only visible change is a README line.

## Out of scope
- Changing any AIM-5 rule to win back uncounted writes (Outcome 3 only measures).
- The AIM-5 review leftovers in Plane AIM-7 (test gaps, a parent that calls setsid during the re-check, the AIM-4 parent-follow rule).
- An exec racing the listing, more than `pid_max` pids between two samples, and the other accepted limits of the parent intents.

## Open questions
None.
