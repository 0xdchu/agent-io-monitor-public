status: verified # draft → planned → building → verified

# Plan: AIM-7 reuse checks limited to the listing, a parent that only moved session, the parent-follow rule, test gaps

Intent: `intent/2026-12-16-aim-7-narrower-reuse-checks.md` (approved 2026-12-16). Branch `aim-7-followups`.

## Files
1. `tests/test_attribution.py`, `tests/test_service.py`, `tests/test_procfs.py`, `tests/fuzz_model.py`: failing tests first; the model passes the listing's range (T1).
2. `agent_io_monitor/attribution.py`: the listing range, the parent re-check without the session id, the parent-follow rule removed (T2).
3. `agent_io_monitor/procfs.py`, `agent_io_monitor/service.py`: `still_holds` with no session id; the listing range passed (T3).
4. `README.md`: Limits (T4).

## Design
Design: not needed: no new component, stored data or outside service. The changes are:
- **Listing range (Outcome 1).**
  - `Tracker.update(..., listing=None)`: `(before, after)` of this listing, cyclic like `new_pids`. `after` None means every pid. When `listing` is None, the since-last-sample `new_pids` is used, as today.
  - `_is_parent` and `_gone_since_listed` test the pid against this range. The AIM-3 "held at both samples" check (`kept`) keeps `new_pids`.
  - In the service, `listing = (before, after)` when the before-read succeeded, else None.
- **Parent re-check (Outcome 2).** `still_holds(pid, start, None)` checks the start time only. `_is_parent` asks with None. The leader and holder checks keep passing the id.
- **Parent-follow rule (Outcome 3).** `_may_join` keeps only the takeover gate.
- **Fuzz model (Outcome 4).** It passes `listing=(before, after)` when the Tracker takes it, and `still_holds` accepts `sid=None`.

## Risks
- **The narrower range lets a real within-listing reuse through.**
  - A pid can be replaced during a listing only if it is handed out during it, so the range is exact when both reads succeed.
  - Check: the AIM-5 probes run with the listing range as well; the fuzz shows 0 wrong.
- **The counter reads race the listing.** The before-read happens before `snapshot_fn`, the after-read after it (AIM-3 order). Check: the service test for the order.
- **Removing the parent-follow rule lets a worker of a left-out process join.** Closing the id covers it. Check: the AIM-4 and AIM-5 takeover tests, and the fuzz.

Tests first: T1

## Tasks

### T1 (main) Failing tests; the model passes the listing range
- allow: `tests/test_attribution.py` `tests/test_service.py` `tests/test_procfs.py` `tests/fuzz_model.py`
- check: `python3 -m py_compile tests/test_attribution.py tests/test_service.py tests/test_procfs.py tests/fuzz_model.py`

### T2 (main) Listing range, parent re-check, parent-follow rule removed
- allow: `agent_io_monitor/attribution.py`
- forbid: `tests/test_attribution.py` `tests/test_service.py` `tests/test_procfs.py` `tests/fuzz_model.py`
- check: `python3 -m unittest tests.test_attribution -q`

### T3 (main) still_holds without a session id; the listing range passed
- allow: `agent_io_monitor/procfs.py` `agent_io_monitor/service.py`
- forbid: `tests/test_attribution.py` `tests/test_service.py` `tests/test_procfs.py` `tests/fuzz_model.py`
- check: `python3 -m unittest discover -s tests -q`
- check: `python3 -m compileall -q agent_io_monitor tests`

### T4 (main) README Limits
- allow: `README.md`
- forbid: `tests/test_attribution.py` `tests/test_service.py` `tests/test_procfs.py` `tests/fuzz_model.py`
- check: `python3 -m unittest discover -s tests -q`

## Proof
1. The new tests fail on the merge base and pass on the branch. (O1, O2, O3, O4) (redgreen: tests/test_attribution.py tests/test_service.py tests/test_procfs.py; python3 -m unittest tests.test_attribution tests.test_service tests.test_procfs -q)
2. Verify and quality:
   - `python3 -m unittest discover -s tests -q` and `python3 -m compileall -q agent_io_monitor tests` pass.
   - `quality.py check --base main` has no finding.
   - `python3 -m agent_io_monitor once --seconds 10` exits 0.
3. Limits: the median of 100 samples on real snapshots stays under 5 ms; `tests.test_fuzz` stays under 5 s.
4. Fuzz, 60,000 seeds: 0 wrong, at most 14.2% uncounted; main for comparison. (O1, O3)
5. Mutations, each caught: (O1, O2, O3, O4)
   - the listing range ignored (always `new_pids`);
   - the listing range used for `kept`;
   - `after` None in the listing treated as no range;
   - the parent re-check comparing the session id again;
   - the leader re-check without the session id;
   - the parent-follow rule back;
   - the three AIM-5 test-gap mutants: the mark without the mixed mark, the mark out of `seen`, the parent-start rule only for a child seen before;
   - `listing` not passed by the service.
6. README Limits (read the section) states the narrower case. (O5)

## Guardrails
1. (AIM-5 recheck MINOR 1) Unsure-child mark without the mixed mark, or not saved; the parent-start rule for a new child -> `tests/test_attribution.py`
2. (AIM-5 recheck MINOR 4) A parent that only calls setsid at the re-check -> `tests/test_attribution.py`, `tests/test_procfs.py`
3. (AIM-6 measurement) Reuse doubt since the last sample instead of during the listing -> `tests/test_attribution.py`, `tests/test_service.py`

## Review log
- Code review 1, hard-reviewer (Fable 5.2, 7d53341): PASS, three MINORs. 1: the fallback paths (counter unread before the listing; the first sample, with no range since an earlier one) had no test; fixed with two tests, and the reviewer's three fallback mutants are now caught. 2: on seeds 60,000 to 299,999, 11 seeds give wrong credits on main (214 process-samples) and on the branch (262); none is wrong only on the branch; the extra 48 are true children, in seed 173353, of a process main already credits wrongly (orphans in the session of a child shell of a process first seen as codex). 3: with more than `pid_max` pids between two samples (out of scope), a leader gone at the re-check is now recorded, so a full counter cycle lets its reused id through (seen with `PID_MAX` 60). 2 and 3 are filed as leftovers.

## Result
1. PASS, redgreen: red on main (exit 1), green on the branch. On main code the new tests fail as follows: the 6 listing-range tests error (no `listing` argument), the parent that moved session and the grandchild of an unsure child fail, and so do the service listing test and `still_holds(..., None)`. The three test-gap tests pass on main, as they should: they pin main's behaviour against the wrong versions (Proof 5).
2. PASS: `python3 -m unittest discover -s tests -q` (228 tests after review 1), `compileall`, `quality.py check --base main` (no findings), `python3 -m agent_io_monitor once --seconds 10` (exit 0).
3. PASS: median 1.95 ms, max 3.55 ms over 100 samples of 795 real processes (re-check, listing range and save included); `tests.test_fuzz` 0.93 s.
4. PASS, fuzz seeds 0 to 59,999: branch 0 wrong, 3,467,834 of 24,565,798 owned process-samples uncounted (14.12%); main 0 wrong, 15.41%. Later seeds are not all clean, on main either (review 1, MINOR 2).
5. PASS, 91 of 96 mutations caught (`scratchpad/aim7_mut.py`: the AIM-5 set ported, less the parent-follow mutant whose rule is gone, plus 12 AIM-7 ones); after review 1 also the reviewer's three fallback mutants (the service passing `(after, after)` or always `(before, after)`, the Tracker ignoring the listing at the first sample), each caught. Every AIM-7 mutant is caught: the listing ignored, used for `kept`, `after` None as no range, the parent re-check with the session id, the leader re-check without it, the parent-follow rule back, the unsure mark without the mixed mark, the mark out of `seen`, the parent-start rule only for a child seen before, the listing not passed, taken from the old mark, and `still_holds(None)` comparing the id. Survivors: "seen dropped in the range" and "takeover forgotten when the root exits" (judged equivalent in AIM-5 Result 5); "starting id from the current parent", "born filled in later" and "born dropped when its id ends" (AIM-4 mutants that also survive on main since AIM-6 replaced their code; out of scope, filed with the leftovers).
6. PASS: README Limits says a leader or a new child's parent is in doubt only when its pid was handed out while that listing ran (since the last sample when the first counter read fails), and that a parent that only moved session is still the parent.
