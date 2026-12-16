status: verified # draft → planned → building → verified

# Plan: AIM-4 exec takeover, the starting session id, reuse inside one listing

Intent: `intent/2026-12-16-aim-4-exec-takeover-and-reuse.md` (approved 2026-12-16). Branch `aim-4-followups`.

## Files
1. `tests/test_attribution.py`, `tests/test_service.py`, `tests/test_procfs.py`, `tests/test_main.py`: failing tests first (T1).
2. `agent_io_monitor/attribution.py`: sample counter, first sightings, exec takeover, starting id, re-check of held ids, the "every id" range (T2).
3. `agent_io_monitor/procfs.py`, `agent_io_monitor/service.py`, `agent_io_monitor/__main__.py`: `still_holds`, the failed after-read, wiring (T3).
4. `README.md`: two Limits lines (T4).

## Design
Design: not needed: no new component, stored data or outside service. The changes inside the Tracker (HARD) are:
- `self.n` counts updates. `first_seen[PKey]` is the update in which each process was first seen. Both are pruned with the snapshot.
- **Exec takeover (Outcome 1).**
  - When a process was in the previous snapshot with `agent` None or another agent name and is now an agent, `took_over[PKey] = n`. An agent that execs another agent counts too: its old session's members keep leading their ids, and a job first seen there in the exec sample would otherwise join the stale session (T1 review 2, MINOR 2).
  - A join through a session id whose `led` session root is in `took_over` requires `first_seen[k] > took_over[root]`. The entry is keyed by the root process and kept while any live member or leader record still names a session with that root, also after the root exits (code review 1, MAJOR 1); a session the root left by exec'ing shares the root, so it is covered too.
  - A process whose parent is listed in the same session id and is not a member does not join through the id: it follows its parent (code review 1, MINOR 2). In the join pass a parent sorts first, so a parent that joins brings the child through the tree walk as before.
  - The join loop gets this one extra condition and nothing else.
  - A leader first seen as an agent is never in `took_over`.
- **Starting id (Outcome 2).**
  - `born[SKey]` is the session id of the agent's parent in the update where the session is first seen, or None when the parent is not in the snapshot. It is recorded once, and forgotten (None) once that id is no longer alive, since its number may later lead an unrelated session (T1 review 1, MAJOR 1).
  - `_note_mixed` uses `born` instead of the parent's current id. Entries are pruned when the session has no live member.
- **Re-check (Outcome 3).**
  - `update(snap, new_pids=None, still_holds=None)`. Inside the range, an id keeps its `led` when a process that was in it at both samples still holds it. A member leader of an id in the range leads it again only when the re-check still finds it (code review 1, MINOR 4: a leader listed, then gone and its id reused before the listing ended); the answer is kept for the update.
  - When `still_holds` is given, "still holds" means `still_holds(pid, start, sid)` returns True; it is called only for those candidates and stops at the first True.
  - `still_holds` None (tests, or no counter) keeps the AIM-3 rule.
- **Failed after-read (Outcome 4).** `new_pids = (after, None)` means every pid may have been handed out: `_handed_out` is True for every id. The held rule (with the re-check) still applies.
- **Service and procfs.**
  - `procfs.still_holds(pid, start, sid, root="/proc")` reads `/proc/<pid>/stat` and returns True only when the start time and session id match. Anything unreadable returns False.
  - `Monitor(..., recheck_fn=None)`.
  - Each step builds the range as follows:
    - `(mark, after)` when both are known;
    - `(mark, None)` when the mark is known and the after-read failed;
    - None otherwise.
  - The mark moves to the before-read only when that read succeeded (AIM-3).
  - `cmd_run` passes `recheck_fn=procfs.still_holds`.

## Risks
- **Legitimate joins refused, the AIM-2 round-2 failure mode.**
  - Outcome 1 can refuse a job that an exec'd agent starts between two samples. That is accepted by the intent, since the order cannot be told.
  - Check: control tests for a job first seen after the takeover sample, and for a leader first seen as an agent.
- **`born` pruned too early or kept too long.** Check: Outcome 2 test plus the AIM-3 starter tests stay green.
- **The re-check is slow or reads too much.** It is called only for ids in the range that have a leader record. Check: Proof 3 benchmark.
- **A failed after-read on a machine where the counter always fails.** The mark is then never set, so the range stays None, as today. Check: a test with a counter that always fails.
- **Removing a mark or join step by accident** (AIM-2 Guardrail 19). Nothing is removed, only conditions are added. Check: the mutations in Proof 4.

Tests first: T1

## Tasks

### T1 (main) Failing tests for every Outcome
- allow: `tests/test_attribution.py` `tests/test_service.py` `tests/test_procfs.py` `tests/test_main.py`
- check: `python3 -m py_compile tests/test_attribution.py tests/test_service.py tests/test_procfs.py tests/test_main.py`

### T2 (main) Exec takeover, starting id, re-check, every-id range
- allow: `agent_io_monitor/attribution.py`
- forbid: `tests/test_attribution.py` `tests/test_service.py` `tests/test_procfs.py` `tests/test_main.py`
- check: `python3 -m unittest tests.test_attribution -q`

### T3 (main) still_holds, failed after-read, wiring
- allow: `agent_io_monitor/procfs.py` `agent_io_monitor/service.py` `agent_io_monitor/__main__.py`
- forbid: `tests/test_attribution.py` `tests/test_service.py` `tests/test_procfs.py` `tests/test_main.py`
- check: `python3 -m unittest discover -s tests -q`
- check: `python3 -m compileall -q agent_io_monitor tests`

### T4 (main) README Limits
- allow: `README.md`
- forbid: `tests/test_attribution.py` `tests/test_service.py` `tests/test_procfs.py` `tests/test_main.py`
- check: `python3 -m unittest discover -s tests -q`

## Proof
1. The new tests fail on the merge base and pass on the branch. (O1, O2, O3, O4) (redgreen: tests/test_attribution.py tests/test_service.py tests/test_procfs.py tests/test_main.py; python3 -m unittest tests.test_attribution tests.test_service tests.test_procfs tests.test_main -q)
2. Verify and quality:
   - `python3 -m unittest discover -s tests -q` and `python3 -m compileall -q agent_io_monitor tests` pass.
   - `quality.py check --base main` has no finding.
   - `python3 -m agent_io_monitor once --seconds 10` exits 0.
3. Limits: on this machine, the median of 100 samples (attribution with the re-check, plus the state save) on real snapshots stays under 5 ms. (O3)
4. Mutations in a scratch copy, each caught by at least one test (the re-check keyed by pid alone proves O5, whose test passes on `main` by design): (O1, O2, O3, O4, O5)
   - Takeover condition removed.
   - `>=` instead of `>` (a process first seen in the takeover sample joins).
   - Takeover never recorded; recorded only from a non-agent.
   - A starting id dropped (then read again) instead of forgotten; the re-check asking only the first holder, or reading ids outside the range.
   - A starting id kept after its id ends; filled in later; the re-check needing every holder, reading every process, or skipped when the range end is unknown; the mark forgotten after a failed after-read.
   - Starting id read from the current parent.
   - `born` recorded again at every sample.
   - Re-check skipped.
   - Re-check keyed by pid alone.
   - The every-id range treated as none.
   - `recheck_fn` not wired.
   - Mark moved on a failed before-read.
5. The AIM-3 mutation script (`scratchpad/aim3_mut.py`) still catches all 32 mutations on the new code. Where a pattern moved, the mutation is ported to it. (O3, O4)
6. README Limits has both lines: an agent first seen after its starter exited, and more than `pid_max` pids between two samples (read the section). (O6)

## Guardrails
1. (AIM-3 code review MINOR 1) Uncounted process adopted by a leader that execs an agent -> `tests/test_attribution.py` (`test_process_running_before_its_leader_execs_an_agent_does_not_join_that_agent`, `test_process_first_seen_with_the_takeover_does_not_join`)
2. (MINOR 3) Starting id read from the current parent -> `tests/test_attribution.py` (`test_new_session_of_an_agent_that_started_a_nested_agent_is_not_marked`)
3. (recheck MINOR 1) Reuse inside one listing -> `tests/test_attribution.py` (`test_id_freed_during_the_listing_is_reused_when_its_old_member_is_gone_after_it`), `tests/test_service.py` (`test_the_service_rechecks_held_ids_after_the_listing`)
4. (recheck MINOR 2) Failed after-read -> `tests/test_service.py` (`test_a_failed_read_of_the_pid_counter_after_a_listing_treats_every_id_as_possibly_reused`)
5. (recheck MINOR 3) Held check keyed by pid alone -> `tests/test_attribution.py` (`test_reused_id_with_a_new_leader_of_the_same_pid_is_not_held`)
6. (T1 review 1, MAJOR 1) Starting id kept after it ended -> `tests/test_attribution.py` (`test_starting_id_that_ended_and_was_reused_marks_nothing`)
7. (T1 review 1, MAJOR 2) Failed after-read forgetting the interval -> `tests/test_service.py` (`test_the_range_after_a_failed_read_still_covers_the_interval`)
8. (T1 review 1, MAJOR 3) Every-id range without the re-check -> `tests/test_attribution.py` (`test_reused_id_is_rechecked_also_when_the_range_end_is_unknown`)
9. (T1 review 1, MAJOR 4) Agent-to-agent exec -> `tests/test_attribution.py` (`test_agent_that_execs_another_agent_leaves_earlier_processes_out`)
10. (T1 review 1, MINOR 5-8) -> `tests/test_attribution.py` (`test_one_holder_still_there_after_the_listing_is_enough`, `test_job_of_a_child_shell_started_before_the_takeover_does_not_join`, `test_recheck_reads_only_processes_holding_an_id_with_a_leader_record`, `test_agent_first_seen_without_its_parent_marks_no_id_later`)
11. (found by mutation) AIM-3 history test masked by the takeover rule -> `tests/test_attribution.py` (`test_mixed_history_survives_the_pid_range_for_a_process_first_seen_after_a_takeover`)
12. (T1 review 2, MINOR 1-5) -> `tests/test_attribution.py` (`test_job_first_seen_when_an_agent_execs_another_agent_joins_neither`, `test_job_in_a_child_shell_session_first_seen_when_its_agent_execs_another_joins_no_session`, `test_starting_id_that_ended_is_not_read_again_from_a_new_parent`, `test_recheck_reads_only_processes_holding_an_id_with_a_leader_record`, `test_one_holder_still_there_after_the_listing_is_enough`)
13. (code review 1, MAJOR 1) Takeover forgotten when the root exits -> `tests/test_attribution.py` (`test_process_running_before_a_takeover_stays_out_after_the_agent_exits`, `test_process_first_seen_with_a_takeover_stays_out_after_the_agent_exits`)
14. (code review 1, MINOR 2) Worker of a left-out process -> `tests/test_attribution.py` (`test_worker_of_a_process_left_out_by_a_takeover_stays_out_with_it`)
15. (code review 1, MINOR 4) Stale listed leader leads its reused id -> `tests/test_attribution.py` (`test_old_leader_listed_before_its_id_was_reused_does_not_lead_it_again`)
16. (found by mutation) History test masked by the parent rule -> `tests/test_attribution.py` (`test_mixed_history_survives_the_pid_range_for_an_orphan_first_seen_after_a_takeover`)

## Review log
- T1 review 1, hard-reviewer (40aa4a2): FAIL (FAIL 1 of T1). MAJOR: no control for a starting id that ends and is reused (the plan-literal Design refused a join `main` makes: a real Design gap, fixed by forgetting `born` when its id ends); Outcome 4's second clause untested; no test of the every-id range with the re-check; the plan's "takeover only for a non-agent" mutation survived (the code now is that rule; an agent-to-agent exec test shows the id is mixed anyway). MINOR: two holders with one gone; takeover through a child shell's session (gate keyed on the session root); re-check reads only ids with a leader record; agent first seen without its parent; Proof 1 claimed redgreen for O5 (moved to Proof 4). All fixed in T1, except MINOR 9 (a counter fake that counts reads, as in AIM-3): accepted, since the fake has no hook between the after-read and the next before-read without tying to another internal order.
- T1 review 2, same hard-reviewer (7dccdfc): PASS; 158 tests; all mutants from review 1 die. 5 MINOR, all fixed: the agent-to-agent test did not exercise the history (job now first seen in the exec sample); takeover from another agent restored (`!=`), since a child shell's session of the old agent would otherwise take a job first seen in the exec sample; a test that the starting id is not read again from a new parent; the re-check limit tested inside and outside the range; the surviving holder listed second. Guardrail 12.
- Code review 1, fresh hard-reviewer (856cb6b): FAIL (FAIL 1 of T2). MAJOR: `took_over` pruned when the exec'd root exits while its session and leader record live on, so processes running before the takeover joined once the agent exited (384 + 275 process-samples in 60,000 seeds). MINOR: a worker forked after the takeover by a left-out process joined through the id; the README takeover line did not match (direct children count, the takeover-sample exclusion and restarts unsaid); a stale listed leader led its reused id again; takeovers forgotten on a restart (out of scope, now in README). Fixed with tests first: Guardrails 13-16.
- Code review recheck, same hard-reviewer (fd8adc6): PASS, no BLOCKER or MAJOR. Gate bypass after the root exits 0 (was 384 + 275 + 293 in 60,000 seeds); every legitimate join the parent rule refuses starts at a takeover-gate refusal. 3 MINOR, filed in Plane AIM-5 per the owner rule; README overstatement (1) and the leader-gone-before-re-check limit (2) corrected in README Limits (EASY, no review). Merged.

## Result

1. PASS, `sdlc-check.py redgreen`: red on the merge base (exit 1), green on the branch.
2. PASS, 166 tests, 0 failed; `compileall` clean; `quality.py check --base main`: no findings; `python3 -m agent_io_monitor once --seconds 10` exit 0.
3. PASS, 799 real processes: attribution with the real re-check over a 5000-pid range, plus the state save, median 1.87 ms, max 2.24 ms over 100 samples (`scratchpad/aim4_bench.py`).
4. PASS, every listed mutation caught (`scratchpad/aim4_mut.py`, 57 in all with Proof 5, including the takeover kept after the root exits, the worker following its parent and the stale leader); two more judged equivalent and dropped (an unpruned `born` entry, which only holds memory; `born` pruned with the session is kept).
5. PASS, the 32 AIM-3 mutations ported to the moved code (starter, `led` range, held ids, `run` wiring) are among the 54, each caught.
6. PASS, README Limits has both lines (an agent first seen after its starter exited; more than `pid_max` pids between two samples) and the takeover line.
