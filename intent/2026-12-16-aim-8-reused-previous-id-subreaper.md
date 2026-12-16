---
status: shipped (PR #8)   # draft → approved → planned → building → verified → shipped (PR #n)
---
# A reused previous id, subreapers, the AIM-6 branches pinned, the fuzz test's time bound
Plane AIM-8. The AIM-6 code review (hard-reviewer, PASS at d5dde10) left these MINORs. Owner rule: merge on PASS, file the MINORs left over. Owner 2026-12-16: "intent AIM 8". The parent intents are `2026-12-15-agent-write-monitor.md` and the AIM-2 to AIM-7 intents in `intent/`. Thresholds, the agent list, the log format, the alert text and the state file format do not change.

## Problem
- **A reused previous id marks an unrelated session (loss only).**
  - Since AIM-6, when a process seen in session id X becomes an agent by the next sample, X counts as an id that agent has been in.
  - X may have ended between the two samples and its number been handed out again to a new session. That new session is then marked as holding the agent, and becomes mixed.
  - Probe on main (cd96968): terminal shell 50 runs 3; between two samples 3 execs codex and calls `setsid()`, session 50 ends, and pid 50 leads claude's new shell. Claude's detached job in that new id 50 counts 0 MB of 5 MB.
- **The tests know only init as the reaper.**
  - On Linux an orphan goes to its nearest ancestor that is a subreaper (on this desktop `systemd --user`), and only otherwise to init (pid 1).
  - A wrong version that uses the previous id only when the agent's parent is pid 1 passes all tests and the fuzz model. With a subreaper it credits 2000 MB to codex.
- **AIM-6 branches without a test.** Nothing pins these:
  - for a process seen before its exec, the parent's id is no longer marked (only its own previous id is);
  - an agent that execs another agent and moves id;
  - a service restart between the two samples.
- **The fuzz test can fail under load.** `tests/test_fuzz.py` asserts that it runs in under 5 seconds (about 1 s now), so a busy machine can fail it while attribution is right.

## Outcome
1. **A previous id that may have been reused is not marked.**
   - Rule (owner decision 2026-12-16, after code review 1): the previous id X of a process that became an agent is left out only when a process listed now has pid X, was not listed at the previous sample, and started after the process that became the agent. Linux hands out no pid still used as a session id, so that proves session X had ended before; the number now leads an unrelated session. The start-time condition (owner decision 2026-12-16, after code review 2) covers a leader the previous listing missed (it forked behind the listing's cursor): a leader starts before every process in its session, so it is not taken for a new one. In every other case X is used, as today: an id that only might have been reused stays marked (a missed write is preferred to a wrong credit).
   - The first rule approved here dropped X whenever nothing listed at both samples vouched for it after the listing. Code review 1 showed that a leader merely unreadable at the re-check then let the agent's leftover process join the other agent (2000 MB to codex; 0 on main).
   - Probe: claude's job in the reused id 50 counts 5 MB.
   - Controls: the AIM-6 probes still credit 0 to the wrong agent when id X stays alive. The cases from code reviews 1 and 2 (X's leader listed, then unreadable at the re-check; X's leader missed by the previous listing) credit 0 to the wrong agent.
2. **Subreapers.**
   - The fuzz model gives some seeds a subreaper: a long-lived process that the seed's terminal shells start under. Orphans go to their nearest subreaper ancestor, else to init.
   - A unit test runs the AIM-6 example with a subreaper instead of init: 0 credited to the wrong agent. The "previous id only when the parent is pid 1" version fails it.
   - The fuzz model credits 0 to the wrong agent on 60,000 seeds. The plan's Result records the uncounted share for main and the branch (a measurement).
   - Owner decision 2026-12-16 (after approval), with the figures corrected after code review 1. A draft of the model, which drew the subreaper on every seed, gave 4 seeds of 60,000 that credit a wrong agent on main. The committed model draws it on odd seeds only, so even seeds keep their old worlds; seeds 0 to 59,999 then give 0 wrong without the widening, and the widening matters for 9 seeds between 60,000 and 299,999. All are one case the monitor cannot see: an agent first seen already as an agent, with an orphan that was started before its exec, in a session id led by a process under it. Agents are exec'd right after the fork that starts them, so this hardly happens on a real machine. The accepted limit of AIM-4 is widened to cover it. Before: a leader first seen as an agent takes its own session id with it. Now: an agent first seen as an agent takes with it every session id that it, or a process under it, leads. The model's description and README Limits say so. This covers the 9 seeds of Plane AIM-9 item 1 above, and part of a tenth (93518). The rest of 93518 is an older accepted limit: an agent first seen after its starter exited.
3. **The AIM-6 branches pinned.** One test each:
   - a process seen before its exec, whose parent's id holds another agent's processes: the parent's id is not marked for the new agent;
   - an agent that execs another agent and moves id: the old id counts for the new agent;
   - a service restart between the two samples: the agent counts as first seen (its parent's id). Owner decision 2026-12-16 (after approval): this is a limit. A process the agent left in its earlier id may then be counted for that id's agent; the probe credits 2000 MB to codex. The test pins today's behaviour, and README Limits says so. Keeping the earlier ids over a restart needs a new state file format, so it gets its own Plane ticket.
4. **The fuzz test's time bound.**
   - The unit test no longer asserts wall time.
   - Each plan's Proof measures it instead, and the plan's Result records it (under 5 seconds on this machine, as AIM-6 set).
5. **Tests.**
   - The Outcome 1 probe fails on main (cd96968).
   - The Outcome 2 unit test and the Outcome 3 tests are controls: they pass on main and on the branch. The Outcome 2 test fails the "parent is pid 1" version.
   - The AIM-2 to AIM-7 tests still pass.
6. **README.** README Limits says that:
   - an agent's previous id is not counted when it may have been handed out again between the two samples;
   - an agent first seen as an agent takes with it the session ids that it and the processes under it lead (Outcome 2);
   - after a restart between the two samples, a process the agent left in its earlier id may be counted for that id's agent (Outcome 3).

## Constraints
- Python 3 standard library only; no new dependency; read-only toward agents.
- The state file keeps its format.

## Coverage
- Who: the owner (reads alerts); the monitor service; whoever runs the tests.
- Trigger: each 60 s sample; each test run.
- Main path: unchanged in order: read the pid counter, list processes, read the counter again, re-check, attribute, save, evaluate.
- Branches and failures:
  - Pid X now held by a process the previous sample did not list, started after the agent's process: X is not marked (Outcome 1).
  - Pid X held by a process the previous listing missed (it started before the agent's process, or in the same clock tick): X is marked.
  - Pid X held by the same process as at the previous sample, or by none listed: X is marked, as today. This includes a leader that is listed but unreadable at the re-check.
  - The pid counter plays no part in this rule, so an unreadable counter changes nothing.
  - Orphans reparented to a subreaper instead of init: the same rules (Outcome 2).
  - A service restart between the two samples: the earlier id is unknown, as AIM-6 set; a process left there may be counted for that id's agent (Outcome 3 pins it; a limit).
- Business rules: when unsure, a process joins no agent session (a missed write is preferred to a write credited to the wrong agent), as in AIM-2 to AIM-7.
- Data and states: no new kind of data is saved.
- Security and privacy: unchanged; no command line is read into logs or messages; the fuzz model uses no real processes.
- UI states: N/A: no screen; CLI output and alert text unchanged.
- Limits: on this machine, with about 850 processes, attribution, the re-check and saving the state stay under 5 ms per sample (median of 100 samples), and the fuzz unit test under 5 seconds; both measured once and recorded in the plan's Result.

Flow: not needed: one rule inside the existing sampling loop, a model change and tests; each branch above is a unit test case.
Usability: not needed: no screen; the only visible change is a README line.

## Out of scope
- With execs during a listing allowed, the model gives 2 seeds wrong only on AIM-6 and 2 only on AIM-5: an exec racing the listing is an older, accepted limit.
- The rest of the AIM-7 leftovers in Plane AIM-9: a full pid-counter cycle between two samples, and the old AIM-4 `born` mutants. AIM-9 item 1 (wrong credits on later fuzz seeds) is covered by the widened limit in Outcome 2.

## Open questions
None.
