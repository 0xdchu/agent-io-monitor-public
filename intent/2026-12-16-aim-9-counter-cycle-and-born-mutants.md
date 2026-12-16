---
status: shipped (PR #9)   # draft → approved → planned → building → verified → shipped (PR #n)
---
# A full pid-counter cycle between two samples, and the old `born` mutants
Plane AIM-9. These are leftovers from the AIM-7 code review (hard-reviewer, PASS) and its mutation run. Owner rule: merge on PASS, file the MINORs left over. Owner 2026-12-16: "intent AIM 9". The parent intents are `2026-12-15-agent-write-monitor.md` and the AIM-2 to AIM-8 intents in `intent/`. Item 1 of AIM-9 (wrong credits on later fuzz seeds) was closed by AIM-8, through the widened first-seen limit. Thresholds, the agent list, the log format, the alert text and the state file format do not change.

## Problem
- **A full pid-counter cycle between two samples.**
  - Since AIM-7, a leader that exits between the listing and the re-check is in doubt only when its pid was handed out during the listing. When the counter makes a whole turn (more than `pid_max` pids) before the next sample, a reused id can then pass as the old one.
  - The AIM-7 reviewer reached it in the fuzz model only with `pid_max` cut to 60.
  - On this machine `pid_max` is 4,194,304. The counter stood at 2,863,460 after 16 days up, about 2 pids a second. A whole turn within one 60 s sample would take about 70,000 new processes a second.
  - README Limits already says that more than `pid_max` pids between two samples go unnoticed.
- **Three old AIM-4 mutants survive** (on main too, since AIM-6): "starting id from the current parent", "born filled in later" and "born dropped when its id ends".
  - Each changes when an agent's starting id (`born`) is read again or forgotten.
  - On 60,000 fuzz seeds each gives exactly the branch's numbers: 0 wrong, and the same 3,464,830 uncounted process-samples.
  - The reason: the starting id marks an id's history (`seen`) at the update the agent is first seen, and `seen` keeps that mark for as long as the id lives. Reading `born` again later only ever yields an id the agent is already in, or nothing.

## Outcome
1. **The counter cycle stays an accepted limit.**
   - No code change.
   - README Limits keeps its line on more than `pid_max` pids between two samples. It adds that this also covers a leader that exits right after a listing.
2. **The three `born` mutants are judged equivalent.**
   - A comment at `born` in `agent_io_monitor/attribution.py` says that the starting id only matters at the update the agent is first seen, and why.
   - The plan's Result records the fuzz numbers of each mutant against the branch.
   - No behaviour change.
3. **Checks.**
   - All tests pass.
   - The fuzz model credits 0 to the wrong agent on 60,000 seeds, with the same numbers as main.
   - The code and README changes are text only. A test of the code's behaviour is not needed: none changes.

## Constraints
- Python 3 standard library only; no new dependency; read-only toward agents.
- The state file keeps its format. Attribution behaviour does not change.

## Coverage
- Who: the owner (reads README and the plan); whoever maintains the code.
- Trigger: none at run time; this is documentation of two accepted points.
- Main path: unchanged.
- Branches and failures:
  - More than `pid_max` pids between two samples: unnoticed (a limit, as today).
  - The starting id read again later: no effect (judged equivalent).
- Business rules: when unsure, a process joins no agent session (a missed write is preferred to a write credited to the wrong agent), as in AIM-2 to AIM-8.
- Data and states: unchanged.
- Security and privacy: unchanged.
- UI states: N/A: no screen; CLI output and alert text unchanged.
- Limits: unchanged; no runtime cost.

Flow: not needed: no runtime change.
Usability: not needed: no screen; the only visible change is a README line.

## Out of scope
- Plane AIM-10: keeping previous session ids over a service restart.
- Removing the `born` state altogether (a refactor with no behaviour change).

## Open questions
None.
