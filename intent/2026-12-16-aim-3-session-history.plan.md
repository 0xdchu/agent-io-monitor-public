status: verified # draft → planned → building → verified

# Plan: AIM-3 session ids remembered over time and across restarts, more hang-prone mounts

Intent: `intent/2026-12-16-aim-3-session-history.md` (approved 2026-12-16). Branch `aim-3-followups`.

## Files
1. `tests/test_attribution.py`, `tests/test_service.py`, `tests/test_procfs.py`, `tests/test_store.py`, `tests/test_main.py`: failing tests first (T1).
2. `agent_io_monitor/attribution.py`: per-id history, the starter's id, reused ids (T2).
3. `agent_io_monitor/procfs.py`, `agent_io_monitor/store.py`, `agent_io_monitor/service.py`, `agent_io_monitor/__main__.py`: mount types, last pid and boot id, the state file, wiring (T3).
4. `README.md`, `intent/2026-12-15-aim-2-review-followups.plan.md`: Limits line, T2 drift note (T4).

## Design
What changes in the Tracker (HARD):
- `mixed` becomes derived from a history: `seen: dict[sid, set[SKey]]`, the agent sessions that have been in each live session id. `_note_mixed` adds to `seen[sid]` (never removes) the sessions of its live members, `led[sid]` (kept, Guardrail 19 of AIM-2), and, for every live agent whose parent is in the snapshot, the agent's session under the parent's session id (Outcome 2: an agent is born in its starter's id). `mixed.add(sid)` once `len(seen[sid]) > 1` (Outcome 1: one after the other counts). `seen` and `mixed` are pruned to live ids, as `mixed` is today. No step of the join loop changes.
- `update(snap, new_pids=None)`: `new_pids = (after, upto)` are the pids the kernel handed out since the previous snapshot, the cyclic range `after < pid <= upto` (wrapping past `pid_max` when `upto < after`). Before attribution, `led` drops every session id in that range unless a process was in that id at both samples (then the id was never free): only an id in that range can have been reused (Linux never hands out a pid still used as a session id). `seen` keeps it (a reused id may stay mixed: a missed write, never a wrong credit). `_lead` puts back a live member leader in the same sample, so a long-lived id the counter passes loses only the record of an exited leader. `None` (unknown) keeps today's behaviour.
- `restore(seen)` sets `seen` and recomputes `mixed`; `export()` returns `seen` as JSON-ready data.

The service (MEDIUM, reviewed with the rest by hard-reviewer):
- `procfs.last_pid()` reads `/proc/sys/kernel/ns_last_pid`, `procfs.boot_id()` reads `/proc/sys/kernel/random/boot_id`; each returns `None` when unreadable.
- `Monitor(..., last_pid_fn=None, boot_fn=procfs.boot_id)`. Each step reads the last pid before and after the snapshot; after a successful update it keeps the "before" value, and the next update gets `(kept before, now after)`, so the range covers everything between the two listings. A skipped snapshot, or a failed read before it, keeps the old mark. `cmd_run` passes `procfs.last_pid`; tests with fake snapshots get no range unless they pass one (a real counter could hit a fake id).
- State file `sessions.json` in the store folder, written by `Store.save_sessions` (temp file in the same folder, mode 0600, `os.replace`), read by `Store.load_sessions` (`None` when missing, `ValueError` when malformed):
  ```json
  {"boot": "5b0c…-uuid", "seen": {"812345": [["claude", 812300, 7654321], ["codex", 812400, 7655000]]}}
  ```
  Loaded on the first step when `boot` equals `boot_fn()`; a different boot, a missing file or a malformed one starts empty (one warning for malformed or unreadable). Saved after each successful update when the exported history differs from the last saved one; a failing save logs once until a save succeeds. `boot_fn()` returning `None`: no load, no save, one warning.
- `once` keeps its own Tracker and never touches the state file (it would overwrite the service's).
- `REMOTE_FS` adds `fuseblk`, `virtiofs`, `coda`, `orangefs`, `beegfs`, `ocfs2`, `gfs2`.

## Risks
- A new mark refuses a legitimate join (undercount, the AIM-2 round-2 failure mode): the history only grows when two sessions have been in an id, which today's simultaneous rule already catches unless the leader `exec`s or the agent moves out unseen. Check: every existing join test stays green; T1 adds a control test where a job still joins with a pid range that does not cover its id, and one after a reboot.
- The pid range drops `led` for a live id the counter passes: Check: test that a live member leader is put back in the same sample and its job still joins.
- The state file grows or is written too often (it is written to the SSD the monitor watches): only live ids with a member are kept; written only on change. Check: size test with 10,000 ids; Proof 3 benchmark.
- A stale or foreign state file: boot id check; malformed file test.
- Removing the old `led` union or the first mark by accident (AIM-2 FAIL 2): no mark or join step is removed; mutation runs in Proof 4.

Tests first: T1

## Tasks

### T1 (main) Failing tests for every Outcome
- allow: `tests/test_attribution.py` `tests/test_service.py` `tests/test_procfs.py` `tests/test_store.py` `tests/test_main.py`
- check: `python3 -m py_compile tests/test_attribution.py tests/test_service.py tests/test_procfs.py tests/test_store.py tests/test_main.py`

### T2 (main) Session id history, starter's id, reused ids
- allow: `agent_io_monitor/attribution.py`
- forbid: `tests/test_attribution.py` `tests/test_service.py` `tests/test_procfs.py` `tests/test_store.py` `tests/test_main.py`
- check: `python3 -m unittest tests.test_attribution -q`

### T3 (main) State file, last pid range, mount types, wiring
- allow: `agent_io_monitor/procfs.py` `agent_io_monitor/store.py` `agent_io_monitor/service.py` `agent_io_monitor/__main__.py`
- forbid: `tests/test_attribution.py` `tests/test_service.py` `tests/test_procfs.py` `tests/test_store.py` `tests/test_main.py`
- check: `python3 -m unittest discover -s tests -q`
- check: `python3 -m compileall -q agent_io_monitor tests`

### T4 (main) README and the AIM-2 plan note
- allow: `README.md` `intent/2026-12-15-aim-2-review-followups.plan.md`
- forbid: `tests/test_attribution.py` `tests/test_service.py` `tests/test_procfs.py` `tests/test_store.py` `tests/test_main.py`
- check: `python3 -m unittest discover -s tests -q`

## Proof
1. The new tests fail on the merge base and pass on the branch (redgreen: tests/test_attribution.py tests/test_service.py tests/test_procfs.py tests/test_store.py tests/test_main.py; python3 -m unittest tests.test_attribution tests.test_service tests.test_procfs tests.test_store tests.test_main -q). (O1, O2, O3, O4, O5, O6)
2. `python3 -m unittest discover -s tests -q` and `python3 -m compileall -q agent_io_monitor tests` pass; `quality.py check --base main` has no finding; `python3 -m agent_io_monitor once --seconds 10` exits 0.
3. Limits: on this machine, median of 100 `Tracker.update` calls on real snapshots plus the state save is under 5 ms; the state file for 10,000 ids is under 1 MB (test). Command in Result. (O3)
4. Mutations in a scratch copy, each caught by at least one test: history not kept (simultaneous only), the starter's id not added, `led` not dropped in the pid range, the range check not cyclic, either range bound moved, history or mixed forgotten in the range, a member leader put back one sample late, state not loaded, boot not compared, restore marking every id mixed, `upto` read before the listing, the mark taken after the listing or moved on a skipped listing, `OSError` on load not caught, an unknown boot not handled, an extra field in the state file, the file world-readable, a failed save warned every time, `run` without the pid counter, each new mount type removed. (O1, O2, O3, O4, O5)
5. A real run: `AIM_STATE=<scratch> timeout 150 python3 -m agent_io_monitor run` writes `sessions.json`, mode 0600, holding only `boot` and `seen` with this boot's id. (O3)
6. `grep -n _may_hang tests/` finds nothing; the AIM-2 plan's Review log has the T2 drift line; README Limits has the restart and reboot line (read the section). (O6, O7)

## Guardrails
1. (AIM-2 review 3, MINOR 1) Leader `exec`s into an agent after another agent left -> `tests/test_attribution.py` (`test_orphan_stays_out_when_the_leading_shell_execs_an_agent_after_another_agent_left`)
2. (MINOR 2) Nested agent moves out through a short-lived child unseen -> `tests/test_attribution.py` (`test_orphan_stays_out_when_a_nested_agent_left_its_starters_session_unseen`)
3. (MINOR 3) Mixed ids lost on restart -> `tests/test_service.py` (`test_mixed_session_id_stays_mixed_after_a_restart`, `test_a_reboot_forgets_the_stored_session_ids`)
4. (MINOR 4) Stale leader after a reused id -> `tests/test_attribution.py` (`test_reused_session_id_does_not_join_the_old_leaders_session`, `test_reused_session_id_check_wraps_past_pid_max`)
5. (MINOR 6) Hang-prone mount types counted as local -> `tests/test_procfs.py` (`test_files_on_every_hang_prone_mount_type_come_after_local_files`)
6. (MINOR 7) Test calling an internal function -> `tests/test_procfs.py` (`test_files_under_an_automount_trigger_with_nfs_on_it_come_after_local_files`, now through `rank_files`)
7. (MINOR 8) Task drift in AIM-2 -> none: recorded in the AIM-2 plan's Review log
8. (T1 review 1, MAJOR 1) Member leader put back one sample late -> `tests/test_attribution.py` (`test_new_shell_and_its_job_first_seen_together_inside_the_pid_range_join_in_that_sample`)
9. (T1 review 1, MAJOR 2) History forgotten inside the pid range -> `tests/test_attribution.py` (`test_mixed_session_id_stays_mixed_when_the_pid_range_covers_it`)
10. (T1 review 1, MAJOR 3) A restore that refuses every join -> `tests/test_service.py` (`test_same_boot_restart_still_lets_a_job_join_an_unmixed_session_id`)
11. (T1 review 1, MINOR 4) Range bounds and the read that ends the range -> `tests/test_attribution.py` (`test_pid_range_excludes_its_lower_bound_and_includes_its_upper_bound`), `tests/test_service.py` (`test_each_update_covers_the_pids_handed_out_during_its_own_listing`)
12. (T1 review 1, MINOR 5) Untested Coverage branches -> `tests/test_service.py` (`test_an_unreadable_state_file_starts_empty_with_one_warning`, `test_an_unknown_boot_keeps_nothing_and_warns_once`, `test_a_skipped_listing_keeps_the_old_pid_mark`, `test_stored_session_ids_no_longer_alive_are_dropped_at_the_first_sample`, `test_session_id_reused_while_the_monitor_was_stopped_credits_no_old_agent`, `test_the_state_file_holds_only_the_boot_and_the_agent_sessions_per_live_session_id`)
13. (code review MINOR 2) Leader record dropped for an id held at both samples -> `tests/test_attribution.py` (`test_session_id_held_by_a_process_seen_at_both_samples_keeps_its_leader_inside_the_pid_range`)
14. (code review MINOR 4) Odd state file raising out of the load -> `tests/test_service.py` (`test_a_state_file_with_odd_keys_starts_empty_without_losing_a_sample`)
15. (code review MINOR 5) History dropped in the range, saving every sample -> `tests/test_attribution.py` (`test_history_of_an_unmixed_session_id_is_kept_inside_the_pid_range`), `tests/test_service.py` (`test_the_state_file_is_written_only_when_it_changes`)
16. (code review MINOR 6) Failed before-read clearing the mark -> `tests/test_service.py` (`test_a_failed_read_of_the_pid_counter_keeps_the_old_mark`)

## Review log
- T1 review 1, hard-reviewer (7831c5a): FAIL (FAIL 1 of T1). MAJOR: a member leader put back one sample late passed; no test that a mixed id stays mixed inside the pid range; no same-boot restart control. MINOR: range bounds and the before-read as `upto` untested; Coverage branches untested (unreadable file, unknown boot, skipped listing keeps the mark, dead ids dropped, id reused while stopped, file contents); a test name holding `_may_hang`; tests tied to an attribute, a fixed number of counter reads and log wording. All fixed in T1 (tests only): Guardrails 8-12.
- T1 review 2, same hard-reviewer (0accc6d): PASS; 130 tests, 38 of 39 own mutants caught (the survivor is equivalent). 1 MINOR, realistic: the unreadable-file test did not pin one warning; fixed by making the load raise `PermissionError` and asserting exactly one warning over 10 samples.
- Code review, fresh hard-reviewer (cd08973): PASS, no BLOCKER or MAJOR; 400,000 fuzz seeds, wrong process-samples 153,209 on main vs 82,303 on head (150,000 seeds). 7 MINOR. Fixed here (they made the head worse than main or cost a sample): 2 `led` dropped for an id the counter passed though a process held it at both samples (realistic: every leaderless id after one pid cycle); 4 a hand-edited state file raising out of the load (one sample lost); 5 no test for `seen` kept in the range or save-on-change; 6 a failed before-read clearing the mark. Filed in Plane AIM-4: 1 an uncounted process adopted by a shell that later execs an agent (31 process-samples in 150,000 seeds; main has the same rule); 3 the starter rule uses the current parent and its current id (broader when the agent later calls `setsid()`, narrower when the starter exited); 7 a stale leader after a full pid cycle inside one range (hypothetical, 4,194,304 pids).
- Code review recheck, same hard-reviewer (f1ae1f3): PASS, no BLOCKER or MAJOR; fixes 2, 4, 5, 6 hold; joins lost on an id held at both samples 238/340/1865 -> 0 over 150,000 seeds per pid space; wrong process-samples 82,304 (main 153,209); AIM-4 items do not block. 3 MINOR, filed in Plane AIM-4 per the owner rule: an id freed and handed out again inside one listing (~40 ms) is now kept by the held-at-both-samples rule; a failed after-read gives that sample no range while the mark advances; no reuse test lists the new leader with a new start (a pid-only `held` survives). Merged.

## Result

1. PASS, `sdlc-check.py redgreen`: red on the merge base (exit 1), green on the branch.
2. PASS, 135 tests, 0 failed; `compileall` clean; `quality.py check --base main`: no findings; `python3 -m agent_io_monitor once --seconds 10` exit 0.
3. PASS, 818 real processes: attribution plus state save median 1.76 ms, max 2.59 ms over 100 samples (`scratchpad/aim3_bench.py`); 10,000 ids with two sessions each: under 1 MB (`test_session_state_for_ten_thousand_ids_is_under_one_megabyte`). On this machine the new rules mark 2 live ids mixed (AIM-2: 0): the `systemd --user` id (no member leads it, so no join changes) and codex's own id, because codex starts a child `codex` that moves to its own session (Outcome 2: an orphan directly in codex's id is now left uncounted).
4. PASS, 32 mutations in a scratch copy (`scratchpad/aim3_mut.py`), each caught (the Proof 4 list plus: held ids not kept in the range, `seen` dropped in the range, saving every sample, a narrow catch on load, the mark cleared on a failed read); the T1 reviewer's own 39 mutants: 38 caught, the survivor equivalent (`led` added to `seen`).
5. PASS, `AIM_STATE=<scratch> timeout 130 python3 -m agent_io_monitor run`: `sessions.json` mode 0600, keys `boot` and `seen` only, `boot` equal to this boot's id, 20 ids.
6. PASS, `grep -rn _may_hang tests/`: 0 hits; the AIM-2 plan's Review log has the T2 drift line; README Limits (and Usage's log line) say a restart in the same boot keeps `sessions.json` and a reboot forgets it.
