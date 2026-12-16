---
status: shipped (PR #7)   # draft → approved → planned → building → verified → shipped (PR #n)
---
# Reuse checks narrowed to the listing, a parent that only moved session, the parent-follow rule, test gaps
Plane AIM-7. The AIM-5 code review recheck (hard-reviewer, PASS at ca36476) left these MINORs, and AIM-6 measured the cost of AIM-5's rules (comment on AIM-7). Owner rule: merge on PASS, file the MINORs left over. Owner 2026-12-16: "intent AIM 7". The parent intents are `2026-12-15-agent-write-monitor.md` and the AIM-2 to AIM-6 intents in `intent/`. Thresholds, the agent list, the log format, the alert text and the state file format do not change.

## Problem
- **AIM-5 counts too little, for a reason that is too wide.** Two AIM-5 checks ask whether a process listed in a sample may have been replaced by a new one with the same pid while the listing ran:
  - a new child's listed parent;
  - a leader that has gone by the re-check.

  Both treat any pid handed out since the previous sample as suspect. A pid can only be replaced during the listing if the kernel handed it out during the listing. So every parent or leader that started between two samples and then exits right after the listing counts as suspect, with no reason. On the fuzz model (60,000 seeds) this is all of AIM-5's extra uncounted share: 15.4% of owned process-samples against 14.0% on AIM-4. A copy limited to pids handed out during the listing gives 14.1%, with 0 wrong credits.
- **A parent that only calls `setsid()` counts as gone.** It does so between the listing and the re-check. The re-check also compares its session id, so its new child is skipped and may never be counted.
- **The AIM-4 parent-follow rule now only costs.** The rule: a process whose listed parent is in its session id and is not counted stays out. Closing a taken-over id (AIM-5) covers every case it guarded. Without it the fuzz model gives 0 wrong credits and counts slightly more.
- **Test gaps.** Each of these wrong versions passes all tests:
  - the mark for a child unsure of its parent, made without marking the id mixed (probe: 2000 MB credited to claude);
  - the mark kept out of the saved history, so it is lost on a restart;
  - the rule "a parent never starts after its child", applied only to a child seen before, so that a new child with a listed parent that started later is not covered.

## Outcome
1. **Reuse checks limited to the listing.**
   - Whether a listed parent or a listed leader may have been replaced by a new process with the same pid is asked only for pids the kernel handed out during that listing: after the counter's value before the listing, up to its value after it, wrapping past `pid_max` as the AIM-3 range does.
   - When the counter could not be read before the listing, the check covers every pid handed out since the previous sample, as today. When it could not be read after it, every pid is suspect, as today.
   - The AIM-5 probes still credit 0 to the wrong agent.
   - The fuzz model credits 0 to the wrong agent on 60,000 seeds, and leaves at most 14.2% of owned process-samples uncounted (a measurement recorded in the plan's Result, not a unit test).
   - The check "held at both samples" (AIM-3) keeps covering every pid since the previous sample: an id can end and be reused at any time between two samples.
2. **A parent that only moved session.** A new child's listed parent that is still alive at the re-check, with the same start time, is its parent, whatever session it is in by then. The re-check of a leader or holder of an id still compares the session id too.
3. **The parent-follow rule removed.**
   - A process no longer stays out just because its listed parent is in its session id and is not counted.
   - The fuzz model still credits 0 to the wrong agent.
   - The AIM-4 and AIM-5 takeover tests still pass.
4. **Tests.**
   - Each wrong version named under Problem fails a test.
   - Each Outcome above has a test that fails on main (b7b8aae).
   - The fuzz model passes the listing's own pid range.
5. **README.** README Limits states the narrower case: a new child or a leader is in doubt only when its parent's or its own pid was handed out during that listing.

## Constraints
- Python 3 standard library only; no new dependency; read-only toward agents.
- The state file keeps its format.

## Coverage
- Who: the owner (reads alerts); the monitor service; whoever runs the tests.
- Trigger: each 60 s sample.
- Main path: unchanged in order: read the pid counter, list processes, read the counter again, re-check, attribute, save, evaluate.
- Branches and failures:
  - The parent's or leader's pid was handed out between the samples, before the listing began: no doubt (Outcome 1).
  - The pid was handed out during the listing, and the parent or leader is gone at the re-check: in doubt, as in AIM-5.
  - The counter could not be read before the listing: the range since the previous sample, as today.
  - The counter could not be read after the listing: every pid is in doubt, as today.
  - A parent alive at the re-check in another session: still the parent (Outcome 2).
  - A parent that cannot be read at the re-check, for any reason: in doubt.
  - A process whose listed parent is in its id and not counted: it may join through the id, as any process (Outcome 3).
  - A service restart: the unsure-child mark stays in the saved history (Outcome 4 pins it).
- Business rules: when unsure, a process joins no agent session (a missed write is preferred to a write credited to the wrong agent), as in AIM-2 to AIM-6.
- Data and states: no new kind of data is saved.
- Security and privacy: unchanged; no command line is read into logs or messages; the re-check reads only process ids, start times and session ids.
- UI states: N/A: no screen; CLI output and alert text unchanged.
- Limits: on this machine, with about 850 processes, attribution, the re-check and saving the state stay under 5 ms per sample (median of 100 samples), measured once and recorded in the plan's Result; the fuzz unit test stays under 5 seconds.

Flow: not needed: rules inside the existing sampling loop; each branch above is a unit test case.
Usability: not needed: no screen; the only visible change is README lines.

## Out of scope
- The AIM-6 review leftovers in Plane AIM-8: a reused previous id, subreapers in the tests and the model, and the fuzz test's time bound.
- An exec racing the listing, more than `pid_max` pids between two samples, and the other accepted limits of the parent intents.

## Open questions
None.
