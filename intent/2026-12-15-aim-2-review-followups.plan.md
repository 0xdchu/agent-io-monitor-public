status: verified # draft → planned → building → verified
# Plan: AIM-1 review follow-ups (AIM-2)

## Files
1. `tests/test_procfs.py`, `tests/test_attribution.py`, `tests/test_rules.py`, `tests/test_service.py`, `tests/test_main.py` (tests first)
2. `agent_io_monitor/procfs.py` (`rank_files`: worker pool over all files, local files first, shared deadline)
3. `agent_io_monitor/attribution.py` (`Tracker.mixed`: sticky ambiguous session ids)
4. `agent_io_monitor/rules.py`, `agent_io_monitor/service.py`, `agent_io_monitor/__main__.py` (boot-clock window, `run_loop`)
5. `intent/2026-12-15-agent-write-monitor.plan.md` (Guardrail 13, Design disk list), `README.md` (How it counts, Alerts, Limits)

## Risks
- Thread pile-up on a hung mount: a fixed pool (at most 16) instead of one thread per file; blocked workers are daemon threads; at most 64 stay alive across calls (`MAX_STAT_WORKERS`), so a send retried every sample on a hung mount cannot pile up threads.
- Undercount from sticky ambiguity: a background job of the outer agent in a session id that once held a nested agent is not counted; the same trade the owner chose for the shared case (undercount over misattribution).
- Suspend: `CLOCK_MONOTONIC` stops during suspend, which would read writes before and after a long sleep as one burst (review round 1); the boot clock counts suspend like the wall clock did.

## Design
- `procfs.rank_files(offsets, timeout=2.0, limit=5000, workers=16)`: candidates are all paths (at most `limit`, largest offset first only when over it); a queue feeds at most `workers` daemon threads, fewer when earlier calls' threads are still blocked (64 alive at most); paths on network and FUSE mounts (`/proc/self/mounts`, longest mount point) are queued after local ones; one deadline; order by mtime, then unstat'ed by offset.
- `attribution.Tracker._assign` (round 2: order-independent): agents become roots; every non-agent descendant of a member joins its parent's session (`_spread`, a walk down the process tree, so the order processes are listed in does not matter); `_note_mixed` marks each session id whose live members, together with the last `led[sid]`, span more than one agent session; `_settle` records session ids led by members (`_lead`) and marks again; then a process joins through its session id when the id is led and not in `mixed`, bringing its descendants, and after each join `_settle` runs again (a joined job may lead a new session id holding a nested agent: review FAIL 2); the pass repeats until nothing joins (a process tied on start tick and listed before the job that leads its session id). `mixed` is pruned to live session ids like `led`. Cost on this machine: 1.6 ms per update for 848 processes.
- `rules.Evaluator.feed(t0, t1, deltas, m0=None, m1=None)`: history positions and the span use `m0`/`m1` (steady clock) when given, else `t0`/`t1`; repeat and day use wall `t1`. `Monitor.step(t, mono=None)` keeps the previous mono and passes both; the CLI's `run_loop` passes `steady_clock()` (`CLOCK_BOOTTIME`).

Tests first: T1

## Tasks

### T1 (main) Tests for the three fixes and the read-error test without patching
- allow: `tests/**`
- check: `python3 -m py_compile tests/test_procfs.py tests/test_attribution.py tests/test_rules.py tests/test_service.py tests/test_main.py`

### T2 (main) Code: file ranking, sticky ambiguous session ids, boot-clock window
- allow: `agent_io_monitor/**`
- forbid: `tests/**`
- check: `python3 -m unittest discover -s tests -q`
- check: `python3 -m compileall -q agent_io_monitor tests`

### T3 (main) AIM-1 plan text and README
- allow: `intent/**` `README.md`
- forbid: `tests/**`
- check: `python3 -m unittest discover -s tests -q`

## Review requirements
- T1 HARD
- T2 HARD
- T3 EASY

## Proof
1. The new tests fail on main and pass on the branch. (O1, O2, O3) (redgreen: tests/test_procfs.py tests/test_attribution.py tests/test_rules.py tests/test_service.py tests/test_main.py; python3 -m unittest discover -s tests -q)
2. `python3 -m unittest discover -s tests -q` and `python3 -m compileall -q agent_io_monitor tests` pass on the branch; `python3 -m agent_io_monitor once --seconds 10` exits 0. (O1, O2, O3, O4)
3. The AIM-1 plan's Guardrail 13 names tests that exist (`grep` of each name in `tests/`), and its Design lists every skipped disk prefix in `SKIP_DISKS`. (O4)

## Review log
- Round 1, hard-reviewer (fresh, dbea125): FAIL, 1 MAJOR and 4 realistic MINOR. MAJOR: a shell that starts a nested agent in the background and exits before a sample sees both sessions leaves the session id unmarked, so the agent's orphan joins the outer session after the agent exits (4980 MB credited to claude in a probe; main does the same). MINOR: hung paths with large offsets starve the stat pool (a local SQLite file ranked 21 of 22); `__main__` not guarded by a test; `CLOCK_MONOTONIC` leaves suspend out of the window (a false alert after a 10 h suspend); T2 commit 859d518 added two tests and edited the intent (drift; nothing weakened). loop.py could not record the FAIL (stale install). Fixed with tests first (Guardrails 7-11); found while fixing: a shell, nested agent and orphan first seen in one sample joined the outer session (Guardrail 8).

- Round 2, hard-reviewer (fresh, 62b6921): PASS, no BLOCKER or MAJOR; 4 realistic MINOR: owners taken before members placed through their parent (a nested agent that calls setsid() after forking: 3999 MB to claude); membership depending on listing order (same start tick, lower pid: 899 MB); the pre-assignment mark untested (a leading shell exec'ing into an agent); two mounts on one mount point classed by the first (autofs, then NFS). Fixed with tests first and sent back to the same reviewer (Guardrails 12-15); mutations showed the second mark and the owners clause redundant after the tree walk, so both were removed.
- Round 2 fixes back to the same hard-reviewer (563bc55): FAIL, 1 MAJOR (removing the second mixed mark reopened a wrong join: a leader placed by the walk from a session-id join is recorded after the only mark, so a nested agent's orphan in that leader's session id joins claude after the agent exits; 4000 MB in a probe, 0 on 62b6921) and 1 realistic MINOR (the same late `_lead` delays a legitimate join by one sample, so a detached child's earlier writes are missed). Second FAIL for T2: stopped for the owner. loop.py could not record the FAIL (stale install). Owner decision 2026-12-15: fix (settle leaders and marks after each join, repeat until nothing joins) with tests first, then a fresh hard-reviewer on the whole branch; merge on PASS, MINORs only go to AIM-3 and merge.
- Round 3, hard-reviewer (fresh, 6581b0e): PASS, no BLOCKER or MAJOR; 400,000 fuzz runs against a ground truth, head strictly better than main on the same seeds (0 refused or late legitimate jobs, main 159 and 1348). 8 MINOR (6 realistic, 2 hypothetical: an id whose sessions were never present together; setsid through a short-lived child; `mixed` lost on restart; stale `led` after pid reuse; quadratic settle for thousands of jobs; more hang-prone mount types; a test calling `_may_hang`; task drift), filed in Plane AIM-3 per the owner decision; merged.
- Task drift (recorded in AIM-3, from round 3 MINOR 8): T2's contract forbade `tests/**`, yet commits 563bc55 and 6581b0e under T2 added tests (the round 1 and FAIL 2 regression tests). Nothing was weakened; those tests should have gone through T1.

## Guardrails
1. (AIM-1 final review 1) Offset-0 files cut before the mtime ranking -> `tests/test_procfs.py` (`test_rank_files_ranks_more_than_two_hundred_files_by_mtime`)
2. Thread pile-up on a hung mount -> `tests/test_procfs.py` (`test_rank_files_uses_a_bounded_number_of_threads_on_a_hung_mount`, `test_retried_alerts_on_a_hung_mount_do_not_pile_up_threads`)
3. (AIM-1 final review 2) Nested agent's orphan joins the outer session after the nested agent exits -> `tests/test_attribution.py` (`test_orphan_of_a_nested_agent_stays_out_after_the_nested_agent_exits`, `test_a_mixed_session_id_is_forgotten_once_it_disappears`; checked by behaviour, not by the internal set)
4. (AIM-1 final review 3) Wall-clock step moves the rate alert -> `tests/test_rules.py` (`test_wall_clock_step_back_does_not_delay_the_alert`, `test_wall_clock_step_forward_does_not_bring_the_alert_forward`), `tests/test_service.py` (`test_wall_clock_step_back_does_not_delay_the_alert`)
5. (AIM-1 final review 4, 5) Plan text out of date -> none: AIM-1 plan Guardrail 13 and Design disk list fixed (Proof 3)
6. (AIM-1 final review 6) Test patching a private function -> `tests/test_procfs.py` (`test_unexpected_read_error_raises_instead_of_dropping_the_process`, now through `snapshot()` with a directory in place of a thread's `io`)
7. (R1 MAJOR) Shell exited before both sessions were seen together -> `tests/test_attribution.py` (`test_orphan_stays_out_when_the_shell_exited_before_both_sessions_were_seen_together`)
8. (found fixing R1) Shell, nested agent and orphan first seen in one sample -> `tests/test_attribution.py` (`test_shell_nested_agent_and_orphan_all_first_seen_together_join_neither`)
9. (R1) Hung paths starving local files -> `tests/test_procfs.py` (`test_local_files_are_checked_before_files_on_a_network_mount`)
10. (R1) Entry point not passing the steady clock -> `tests/test_main.py` (`test_loop_passes_wall_time_and_the_steady_clock_to_each_step`)
11. (R1) Suspend left out of the window -> `tests/test_main.py` (`test_steady_clock_is_the_boot_clock_which_counts_suspend`)
12. (R2) Nested agent changing its session after forking -> `tests/test_attribution.py` (`test_nested_agent_that_changes_its_own_session_after_forking_leaves_its_orphan_out`)
13. (R2) Membership depending on listing order -> `tests/test_attribution.py` (`test_membership_does_not_depend_on_the_order_processes_are_listed`, `test_background_job_that_joined_through_its_session_brings_its_detached_child`, `test_session_led_by_a_member_that_joined_through_its_session_keeps_its_orphans`)
14. (R2) Leading shell exec'ing into an agent -> `tests/test_attribution.py` (`test_orphan_of_a_shell_that_exec_ed_into_an_agent_joins_nobody`)
15. (R2) Several mounts on one mount point -> `tests/test_procfs.py` (`test_a_mount_point_with_an_automount_trigger_and_nfs_on_it_may_hang`)
16. (FAIL 2 MAJOR) Nested agent in a session id led by a member placed after the only mark -> `tests/test_attribution.py` (`test_nested_agent_in_a_session_opened_by_a_job_that_joined_through_its_session`)
17. (FAIL 2 MINOR) Legitimate join one sample late -> `tests/test_attribution.py` (`test_session_led_by_a_member_that_joined_through_its_session_keeps_its_orphans`, now asserting the full 3000 MB in the first sample)
18. (found fixing FAIL 2) One pass misses a process listed before the job that leads its session id -> `tests/test_attribution.py` (`test_process_listed_before_the_job_that_leads_its_session_joins_in_the_same_sample`)
19. Removing code because no mutation fails it (FAIL 2's cause) -> none: a mark or join step is removed only with a test of the scenario it served, not on a surviving mutation alone

## Result

1. PASS, `sdlc-check.py redgreen`: red on the merge base (exit 1), green on the branch.
2. PASS, 101 tests, 0 failed (`python3 -m unittest discover -s tests -q`); `compileall` clean; `quality.py check --base main`: no findings; `python3 -m agent_io_monitor once --seconds 10` exit 0. 17 mutations in a scratch copy, each caught: the mixed check removed (10 tests fail), the mark against the last leaders removed (1), `_settle` after a join removed (2), `_lead` in `_settle` removed (4), the mark in `_settle` removed (1), one join pass only (1), the first tree walk removed (20), the walk from a joined job removed (3), the old two-owner rule (2), mixed pruning removed (1), the last mount on a point only (1), local-first order removed (1), the thread cap removed (1), the loop passing wall time only (1), `CLOCK_MONOTONIC` for the boot clock (1), the window on wall time (3), the service passing wall time (1).
3. PASS, both Guardrail 13 test names of the AIM-1 plan found once each in `tests/test_attribution.py`; Design lists every prefix of `SKIP_DISKS` (loop, ram, zram, dm-, md, sr, fd).
