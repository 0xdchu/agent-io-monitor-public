status: verified # draft → planned → building → verified

# Plan: AIM-5 workers of a left-out process, a leader gone before its re-check, parentage across pid reuse

Intent: `intent/2026-12-16-aim-5-left-out-workers-and-recheck.md` (approved 2026-12-16). Branch `aim-5-followups`.

## Files
1. `tests/test_attribution.py`, `tests/test_service.py`, `tests/test_procfs.py`, `tests/test_main.py`, `tests/helpers.py`, `tests/test_hygiene.py`, `tests/test_store.py`: failing tests first, and every test folder removed when its test ends (Outcome 6); AIM-4 tests whose expectation Outcome 1 changes are updated in the same task (T1).
2. `agent_io_monitor/attribution.py`: closed ids, the holder rule for a gone leader, parentage across reuse (T2).
3. `agent_io_monitor/procfs.py`, `agent_io_monitor/service.py`, `agent_io_monitor/__main__.py`: the listing-start clock and its wiring (T3).
4. `README.md`: Limits lines (T4).

## Design
Design: not needed: no new component, stored data or outside service. The changes inside the Tracker (HARD) are:
- **Closed ids (Outcome 1).**
  - Before each pass of the join loop, every non-member `k` in a led, non-mixed id whose join the takeover gate refuses (`took_over[root]` set and `first_seen[k] <= took_over[root]`) adds that id to `self.mixed`. Such a `k` is, by definition, a process left out by the takeover. This covers every id the taken-over session leads, also a child shell's (T1 review 1, MAJOR 1).
  - Doing it before the pass, not inside it, makes it independent of the order processes are visited in.
  - `mixed` is pruned when the id dies and is rebuilt from `seen` on a restart, so a closed id is forgotten on a restart, and nothing new is saved.
  - Ids that no gate refusal touches are unchanged. A takeover in an id with no left-out process never closes it.
  - The AIM-4 gate and the parent-follow rule stay as they are. They still matter in the takeover update itself, for the processes that are not yet refused.
- **Gone leader with a holder (Outcome 2).**
  - `update(..., listed_at=None)`: the kernel clock tick (the unit of `Proc.start`) read just before the listing began.
  - In `_gone_since_listed`, a leader in the range that the re-check no longer finds is still taken as the id's leader when any process listed in the same id, with `start < listed_at`, still holds the id at the re-check. The same tick counts as not before.
  - The answer is memoised per id for the update.
  - With `listed_at` None, only the leader itself counts, as in AIM-4.
- **Parentage across reuse (Outcome 3).**
  - A child skipped by these rules is unsure: it joins nothing in that update (not through its id either), and the listed parent's session is added to `seen` of the child's id, which marks it mixed when another session leads or has been in it (code review 1, MAJOR 1).
  - In `_spread`, a child `c` of a listed parent `k` does not join through `k` when all three hold:
    - `k`'s pid is in the range;
    - the re-check no longer finds `k` (`still_holds(pid, start, its listed sid)`, memoised per update);
    - `c` was first seen in this update.
  - With no `still_holds`, it behaves as today.
  - At the next sample the child is matched to the parent it then has.
  - Nor, for a new child of a parent whose pid is in the range, when both have the same start and it is at or after `listed_at` (T1 review 2, MINOR 3: order unknown).
  - A child never joins through a listed parent whose start is later than its own (T1 review 1, MINOR 4: a stranger's child listed first, its parent's pid then handed out to a member's new child; also on main).
- **Service and procfs.**
  - `procfs.boot_ticks()` returns `int(clock_gettime(CLOCK_BOOTTIME) * SC_CLK_TCK)`, the clock `/proc/<pid>/stat` start times use. It returns None on any error.
  - `Monitor(..., ticks_fn=None)` reads it just before `snapshot_fn` and passes it as `listed_at`.
  - `cmd_run` passes `ticks_fn=procfs.boot_ticks`.

## Risks
- **Legitimate joins refused (the AIM-2 round-2 failure mode).**
  - Outcome 1 closes an id that has a left-out process. The intent accepts that the agent's own orphans there are lost.
  - Check: a control in which a takeover with no left-out process still lets a later orphan join; a control in which the agent's direct child is still counted.
- **The holder rule lets a reused id through (Outcome 2 against the AIM-4 reuse probes).** A process started after the listing began, and the same tick, must not count.
  - Check: the AIM-4 reuse tests stay green; a same-tick control.
- **Clock mismatch.** If `boot_ticks` ran on a different clock from `Proc.start`, holders could be misjudged.
  - Check: a procfs test that a child started after a `boot_ticks()` read has `start >= ticks`, and the read is `>=` the start of the running process.
- **Parentage skip too wide.**
  - Check: controls with the parent still there, the parent outside the range, and a child seen at an earlier sample.
- **Re-check cost.**
  - Check: Proof 3 benchmark.

Tests first: T1

## Tasks

### T1 (main) Failing tests for every Outcome
- allow: `tests/test_attribution.py` `tests/test_service.py` `tests/test_procfs.py` `tests/test_main.py` `tests/helpers.py` `tests/test_hygiene.py` `tests/test_store.py`
- check: `python3 -m py_compile tests/test_attribution.py tests/test_service.py tests/test_procfs.py tests/test_main.py tests/helpers.py tests/test_hygiene.py tests/test_store.py`

### T2 (main) Closed ids, holder rule, parentage across reuse
- allow: `agent_io_monitor/attribution.py`
- forbid: `tests/test_attribution.py` `tests/test_service.py` `tests/test_procfs.py` `tests/test_main.py` `tests/helpers.py` `tests/test_hygiene.py` `tests/test_store.py`
- check: `python3 -m unittest tests.test_attribution -q`

### T3 (main) boot_ticks and wiring
- allow: `agent_io_monitor/procfs.py` `agent_io_monitor/service.py` `agent_io_monitor/__main__.py`
- forbid: `tests/test_attribution.py` `tests/test_service.py` `tests/test_procfs.py` `tests/test_main.py` `tests/helpers.py` `tests/test_hygiene.py` `tests/test_store.py`
- check: `python3 -m unittest discover -s tests -q`
- check: `python3 -m compileall -q agent_io_monitor tests`

### T4 (main) README Limits
- allow: `README.md`
- forbid: `tests/test_attribution.py` `tests/test_service.py` `tests/test_procfs.py` `tests/test_main.py` `tests/helpers.py` `tests/test_hygiene.py` `tests/test_store.py`
- check: `python3 -m unittest discover -s tests -q`

## Proof
1. The new tests fail on the merge base and pass on the branch. (O1, O2, O3, O4) (redgreen: tests/test_attribution.py tests/test_service.py tests/test_procfs.py tests/test_main.py; python3 -m unittest tests.test_attribution tests.test_service tests.test_procfs tests.test_main -q)
2. Verify and quality:
   - `python3 -m unittest discover -s tests -q` and `python3 -m compileall -q agent_io_monitor tests` pass.
   - `quality.py check --base main` has no finding.
   - `python3 -m agent_io_monitor once --seconds 10` exits 0.
3. Limits: on this machine, the median of 100 samples (attribution with the re-check, plus the state save) on real snapshots stays under 5 ms.
4. Fuzz: a seeded fuzz script (`scratchpad/aim5_fuzz.py`, 60,000 seeds) models samples, takeovers with left-out processes, their forks through short-lived children, leaders exiting between listing and re-check, and pids handed out again within one listing. It credits 0 process-samples to the wrong agent on the branch, and more than 0 on `main` (7d69645). It also counts the process-samples of the three probe shapes that main counted and the branch loses, as a measure. (O1, O2, O3)
5. Mutations in a scratch copy, each caught by at least one test: (O1, O2, O3)
   - The closing pre-pass removed.
   - The pre-pass closing every taken-over id, also with no left-out process.
   - The holder rule removed.
   - The holder rule taking `start <= listed_at`.
   - The holder rule ignoring `listed_at`.
   - The parentage skip removed.
   - The parentage skip without the range test.
   - The parentage skip without the first-seen test.
   - `ticks_fn` not wired.
   - `listed_at` read after the listing.
   - From T1 reviews 1 and 2: the closing with `<`; closing only the root's own id; closing every taken-over id; closing saved in `export()`; the holder from any id and asked with its own id; the skip with no re-check; the parent-start rule removed or `>=`; the same-tick rule removed; `boot_ticks` rounding, on the monotonic clock, or in seconds.
6. The AIM-4 mutation script (`scratchpad/aim4_mut.py`) still catches all 57 mutations on the new code. Where a pattern moved, the mutation is ported to it, or it is judged equivalent with a reason. (O4)
7. README Limits (read the section): the two lines made untrue are gone, and the three remaining cases are named. (O5)

8. `python3 -m unittest discover -s tests -q` leaves the number of entries in `/tmp` unchanged, and `tests/test_hygiene.py` passes. (O6)

## Guardrails
1. (AIM-4 recheck MINOR 1) Worker of a left-out process after it exits, or through a short-lived child -> `tests/test_attribution.py`
2. (AIM-4 recheck MINOR 2) Leader gone before its re-check, id still held -> `tests/test_attribution.py`, `tests/test_service.py`
3. (AIM-4 recheck MINOR 3) Parentage matched by pid alone across reuse -> `tests/test_attribution.py`
5. (found by the fuzz) A child skipped by the parentage rule joined through an id another agent leads -> `tests/test_attribution.py` (`test_child_of_an_agent_gone_at_the_recheck_does_not_join_the_id_it_was_left_in`)
6. (code review 1, MAJOR 1) An unsure child joining another agent's id at the next sample -> `tests/test_attribution.py` (`test_child_of_an_agent_gone_at_the_recheck_stays_out_of_the_id_later`)
4. (found 2026-12-16, `/tmp` out of inodes) Tests leaking temporary folders -> `tests/test_hygiene.py` (`test_a_temp_dir_is_removed_when_its_test_ends`, `test_tests_make_temporary_folders_only_through_temp_dir`)

## Review log
- T1 review 1, hard-reviewer (01aae28): FAIL (FAIL 1 of T1). MAJOR: no test for a process first seen in the takeover sample whose worker outlives it (`<` mutant), nor for a child shell's id (intent Rule reworded to name it); re-check fakes ignored the session id, so a holder from another id passed; O3 controls asserted only the late sample, and no control that ids without a left-out process stay open. MINOR: a listed parent that started after its child (also on main; added to Outcome 3 as a strictly safe rule); start times inconsistent with the stories; a skipped child barred for good, the skip without a re-check, closed ids saved, `round()` in `boot_ticks` all survived. All fixed in T1.
- T1 review 2, same hard-reviewer (0f21372): FAIL (FAIL 2 of T1; stopped and asked the owner, who approved the intent edits and said go on, 2026-12-16). MAJOR: the real-child test at the Design's word joins through claude's id at once, so it wanted (0, 2000 MB) where the Design gives (1 MB, 2000 MB), and the other O3 controls then said nothing about the skip; the AIM-1 fixture `test_pid_reuse_is_a_new_process` had a child started before its parent, which the new parent-start rule refuses. Both already fixed in 8c48886 (fixture start times; expectation (1 MB, 2000 MB), plus an unled-id test where the child joins only at the next sample). MINOR: same-tick parent and child in the range; no control with the parent in another session than its new child; Proof 5 list not updated; intent edited after approval without owner re-approval.
- 2026-12-16: the mutation run stopped with `/tmp` out of inodes (tmpfs, 1,048,576): 64,832 folders left by the test suite (every run, every mutation run, every review run). Owner: "free it up" (translated). 64,772 folders holding only this suite's files were removed (60 other `tmp*` folders kept), `/tmp` back to 45% of inodes; tests now remove their folders (Outcome 6).

- After T1 review 2 (owner: go on): same-tick rule for a new child and its parent in the range (MINOR 3), a control with the parent in another session (MINOR 4), the clock id checked, Proof 5 list updated. The fuzz (Proof 4) then found that a child the parentage rule skips still joined through its session id in the same sample, which another agent may lead: 2 wrong process-samples per such case, absent on `main`. Fixed: such a child joins nobody that sample (Design, Outcome 3 as written), Guardrail 5. The "seen dropped in the range", "takeover forgotten when the root exits" and "worker follows its left-out parent" mutants now survive: closing a takeover's id covers every process they guarded (a codex orphan present at a takeover is either a member, so the id is mixed at once, or left out, so the id closes); judged equivalent, see Result 5.
- Code review 1, fresh hard-reviewer (14fd8d1): FAIL (FAIL 1 of T2). MAJOR: a child skipped as unsure of its parent joined through its id at the next sample, once reparented, and that id may be led by another agent (a nested codex with an unknown starting id exits in the re-check moment: its child went to claude; main credits codex). Fixed: the listed parent's agent session counts as having been in the child's id, so an id led by another agent becomes mixed (Guardrail 6). MINOR: Proof 4 not 0 (already recorded in Result 4, pre-existing shape filed as AIM-6); test gaps (a closed id reopening once its agent and the left-out process exited, the leader's own re-check with a tick, the `start == listed_at` boundary for parent and child, the parent-start rule without a range, closing with init listed): tests added, each such mutant now caught; README line on unsure children reworded; `boot_ticks` now divides integer nanoseconds as the kernel does (a float product could round up a tick).
- Code review recheck, same hard-reviewer (ca36476; paused once on a model quota limit, the owner added quota): PASS, no BLOCKER or MAJOR. MAJOR 1 holds in variants (claude's shell gone, after a restart); differential fuzz 0 wrong on the branch only in the base model and five variations; branch-only cases appear only beyond accepted limits (more than `pid_max` pids between samples, an exec racing the listing, a sample with no re-check, tick or counter). 4 MINOR: spec drift (the unsure-child rule was only in the Design and README; intent Outcome 3, Constraints and Data now state it, owner approved 2026-12-16), Result 2 count (refreshed), and two filed in Plane AIM-7 per the owner rule (test gaps for the unsure-child mark and a new child with a later-started parent; a parent that only calls setsid in the re-check moment counts as gone). Merged.

## Result

1. PASS, `sdlc-check.py redgreen`: red on the merge base (exit 1), green on the branch.
2. PASS, 205 tests, 0 failed; `compileall` clean; `quality.py check --base main`: no findings; `python3 -m agent_io_monitor once --seconds 10` exit 0.
3. PASS, 876 real processes: attribution with the real re-check over a 5000-pid range and the boot clock, plus the state save, median 2.63 ms, max 3.94 ms over 100 samples, measured while the mutation run loaded the CPU (`scratchpad/aim5_bench.py`).
4. PASS for the AIM-5 shapes, `scratchpad/aim5_fuzz.py`, 60,000 seeds: branch 279 wrong process-samples in 2 seeds (15670, 46636), main 7,859 in 278 seeds. Both branch seeds give the same count on main: a process execs into an agent, leaves a process in its id through a short-lived child and calls setsid(), all between two samples (pre-existing, filed as Plane AIM-6). Same after code review 1 (26d235f). Uncounted owned process-samples: branch 15.4%, main 14.0% (closed ids and unsure parents; the model is far busier with execs than a real machine), measure filed in AIM-6. The model keeps execs out of the listing window (an exec racing the listing is an older, separate limit) and accepts the documented limits (an agent that lived less than a sample; a leader first seen already as an agent, with what it started; children of an exec'ing process).
5. PASS, 82 of 85 mutations caught on 26d235f (`scratchpad/aim5_mut.py`: the 57 AIM-4 mutations ported, and 28 AIM-5 ones, Proof 5 list, the unsure-child joins and the code review 1 mutants). Three survive and are judged equivalent: "seen dropped in the range", "takeover forgotten when the root exits" and "worker does not follow its left-out parent". Closing a takeover's id covers every process they guarded, and on 20,000 fuzz seeds each gives the same wrong count as the branch (2). The third even counts 1,087 more owned process-samples, so the AIM-4 parent-follow rule now only costs (noted in AIM-6).
6. PASS, the AIM-4 mutations ported and caught, except the two equivalent ones in 5.
7. PASS, README Limits (read the section): the takeover line now says the session is closed to the agent, the agent's own background processes included, and its direct children are counted; the leader-gone line names the older holder; the new-child line says it is counted for no agent in that sample and matched again at the next.
8. PASS, the suite leaves no `aim-test-*` folder; over the whole 80-mutation run no test folder was left (`/tmp` inodes moved by other users of the machine only); `tests/test_hygiene.py` passes.
