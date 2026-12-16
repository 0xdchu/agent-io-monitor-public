status: verified # draft → planned → building → verified
# Plan: Monitor AI agents' disk writes and alert early (AIM-1)

## Files
1. `tests/helpers.py`, `tests/test_attribution.py`, `tests/test_rules.py`, `tests/test_store.py`, `tests/test_procfs.py`, `tests/test_notify.py`, `tests/test_service.py` (tests first)
2. `agent_io_monitor/__init__.py`, `agent_io_monitor/procfs.py` (read `/proc`, `/sys`)
3. `agent_io_monitor/attribution.py` (sessions and per-sample deltas)
4. `agent_io_monitor/rules.py` (rate window, daily total, repeats)
5. `agent_io_monitor/notify.py` (message text, send through `cos-tg-send`)
6. `agent_io_monitor/store.py` (JSONL log, retention, day totals)
7. `agent_io_monitor/service.py` (one sample step: attribute, log, evaluate, send)
8. `agent_io_monitor/__main__.py` (CLI: `run`, `once`, `report`, `test-alert`)
9. `systemd/agent-io-monitor.service`, `install.sh`, `README.md`

## Risks
- Double counting: only per-thread counters are read, each thread counted from its last seen value. Caught by attribution tests (reaped child, nested agent exit, pid reuse, hidden then readable).
- A runaway hidden from the monitor: an agent's write bug runs in long-lived threads, which are counted every sample; short-lived processes are not (owner decision). Caught by the service test of a runaway session.
- False alarm right after start: a session needs a full 15-minute window, and the first sample is only a baseline. Caught by rules tests.
- Alert spam or silence: repeat interval counted from the last sent message, restored from the alert log after a restart; failed send retried. Caught by rules and service tests.
- Leaking secrets: cmdlines are read for matching only, never stored or sent; paths cleaned to UTF-8. Caught by procfs and service tests.
- Own SSD writes: one JSONL line per sample with only active sessions; checked in the live run.

## Design
```
systemd --user ──> python3 -m agent_io_monitor run
   every 60 s: procfs.snapshot() ──> attribution.Tracker.update() ──> per-session deltas
                                         │                               │
                                         ▼                               ▼
                                  store.append_sample()           rules.Evaluator.feed()
                                                                         │ due alerts
                                                                         ▼
                                  store.append_alert() <── notify.send() ──> ~/.local/bin/cos-tg-send - ──> Telegram (CoS topic)
```
- Stack: Python 3 stdlib (same as the other tools on this machine); no root, no dependency.
- `procfs.Proc`: pid, ppid, start (clock ticks, from `/proc/<pid>/stat` field 22), comm, cwd, agent, threads (`(tid, write_bytes)` from `/proc/<pid>/task/<tid>/io` for every thread, `None` when the kernel hides it). pgid, sid, image (`(startcode, startstack)` from stat: a new stack address means an exec). Agent match: `comm` without `.exe`, or the basename of argv[0], or of argv[1] when argv[0] is an interpreter (node, bun, deno, python*), is in the agent list. Argv is never kept. Paths are cleaned to valid UTF-8.
- `attribution.Tracker` (owner decision 2026-12-15, after review round 3): keeps the previous snapshot and `members[(pid,start)] -> session key`, sticky until the process exits (a process that detaches stays). An agent process opens its own session `(agent, pid, start)` (also when a member exec()s into an agent); a new non-agent process joins its parent's session if the parent is a member, otherwise the session of a member that leads its session id, when no other agent session has processes in that session (a background job whose shell exited). The first snapshot is a baseline. Bytes per session = Σ over its members' threads of (now − last seen value); a thread new in a process seen before, or every thread of a new process, counts from 0; a hidden thread (`None`) keeps its last seen value, and one never seen readable, or every thread of a process whose image changed (exec), only sets a baseline. Per-process counters are never used, so a dead child's lifetime bytes folded into its parent can never be counted. Not counted: threads or processes that live less than one sample, and a thread's writes after its last sample. Self = the root's threads; children = the other members' threads.
- `rules.Evaluator`: per session a deque of (time, bytes) for 15 min; fires when the window spans ≥ 15 min and bytes ≥ 2 GB/h × 0.25 h; repeat after 6 h from the last sent; daily total from the store's day sum + this run's deltas; fires once per local day.
- State folder `~/.local/state/agent-io-monitor/`: `samples-YYYY-MM-DD.jsonl` rows `{"t", "disk", "sessions": [{"agent","pid","start","cwd","self","children"}]}` (sessions with a delta of 0 left out), `alerts.jsonl` rows `{"t","rule","agent","pid","start","day","rate_gbh","bytes","sent","error"}` (read back on start, so a restart neither resends nor forgets the daily total). Files older than 30 days removed at the first sample of each day.
- Disk total: Σ sectors written × 512 from `/sys/block/<dev>/stat` of whole disks; loop, ram, zram, device-mapper (`dm-`), md RAID, optical (`sr`) and floppy (`fd`) devices are skipped (`SKIP_DISKS`), so a dm device on top of a disk is not counted twice.
- Outside service: Telegram through `~/.local/bin/cos-tg-send -` (reads text on stdin, holds the token and chat ids itself; exit 0 when posted). Settings via env: `AIM_SEND` (sender path), `AIM_STATE` (state folder), `AIM_AGENTS` (comma list). Defaults as in the intent live in `rules.py` and `procfs.py`.
- Folder tree: `agent_io_monitor/`, `tests/`, `systemd/`, `intent/`, `install.sh`, `README.md`, `CLAUDE.md`.

Tests first: T1

## Tasks

### T1 (main) Tests for attribution, rules, store, procfs, notify and the service step
- allow: `tests/**`
- check: `python3 -m py_compile tests/test_attribution.py tests/test_rules.py tests/test_store.py tests/test_procfs.py tests/test_notify.py tests/test_service.py`

### T2 (main) Core: procfs, attribution, rules, notify, store, service
- allow: `agent_io_monitor/**`
- forbid: `tests/**`
- check: `python3 -m unittest discover -s tests -q`
- check: `python3 -m compileall -q agent_io_monitor tests`

### T3 (main) CLI, systemd unit, installer, README
- allow: `agent_io_monitor/__main__.py` `systemd/**` `install.sh` `README.md` `evidence/**` `CLAUDE.md`
- forbid: `tests/**`
- check: `python3 -m unittest discover -s tests -q`
- check: `bash -n install.sh`

## Review requirements
- T1 HARD
- T2 HARD
- T3 MEDIUM

## Proof
1. Attribution and rules tests fail before the code and pass after it. (O1, O2, O3, O4) (redgreen: tests/test_attribution.py tests/test_rules.py tests/test_store.py tests/test_procfs.py tests/test_notify.py tests/test_service.py; python3 -m unittest discover -s tests -q)
2. `python3 -m unittest discover -s tests -q` passes on the branch. (O5)
3. `python3 -m agent_io_monitor once --seconds 10` on this machine lists the running agent sessions and exits 0. (O6) (evidence: evidence/2026-12-15-cli)
4. `python3 -m agent_io_monitor report` after the service ran prints per-agent totals and the disk share; `report 1999-01-01` prints "no data" and exits 1. (O5)
5. After `install.sh`, `systemctl --user is-active agent-io-monitor` prints `active`, and after 10 minutes its memory (`systemctl --user show -p MemoryCurrent`) is under 50 MB and CPU time under 1% of wall time. (O7)
6. A test alert sent with `python3 -m agent_io_monitor test-alert` arrives in the CoS topic (sender exit 0, logged as sent). (O2)
7. README names install, `once`, `report`, settings and where the log lives (section "Use"). (O5, O6, O7)

## Review log
- Round 1, hard-reviewer (T1, T2): FAIL, 2 MAJOR, 6 MINOR. reviewer (T3): PASS, 3 realistic MINOR, 1 hypothetical (no CLI unit tests: out of scope (T3 forbids `tests/**`)). loop.py could not record the FAIL: no run (the loop install is stale, `loop.py start` refused).
- Round 2, hard-reviewer (fresh, whole diff): PASS, 8 realistic MINOR. reviewer (T3, same reviewer, fixes only): PASS.
- Round 2 MINOR fixes go back to the same hard-reviewer: check FAIL (598ceab). New realistic MINORs: a fold reaped by a subreaper member other than the nearest ancestor is never taken off (9 MB reported for 1 MB); pending folds kept forever would pass every test; plan Design and Guardrails 1 and 4 out of date. Second FAIL for T2: stopped for the owner; owner chose fix and a round 3 with a fresh hard-reviewer.
- Round 3, hard-reviewer (fresh, 9eea558): FAIL, 1 MAJOR (competing fold entries: a real fold dropped and counted twice, e.g. a phantom 780 MB after a nested codex exits) and 6 MINOR. Third FAIL: stopped for the owner. Owner decision 2026-12-15: count per-thread counters only (no fold handling; short-lived processes not counted) and keep `antigravity` in the agent list; then a fresh review.
- Round 4, hard-reviewer (fresh, 9c9881d, per-thread design): FAIL, 1 MAJOR (exec from a non-main thread hands its counter to the main thread id: 4 MiB counted twice, proven on this kernel) and 3 MINOR (orphaned background jobs never members; a thread hidden at first sight arriving as a burst; alert files in fd order). Fourth FAIL: owner chose fix all and a fresh review. The exec fix was proven on this kernel: old code 4.0 + 4.0 MiB, new code 4.0 + 0.0 MiB.
- Round 5, hard-reviewer (fresh, 9cc8bfd): PASS, 6 realistic MINOR (exec missed with ASLR off; pipeline partner joining through an agent-led process group; masked addresses of a hidden process read as an exec; any read error read as gone; a nested agent's orphan credited to the outer session; `os.stat` on alert files can hang on a network mount). Fixes go back to the same reviewer: check FAIL (ee3f1a4), 4 MINOR (exec into a briefly hidden program missed after the masked-image fix; offset ranking puts SQLite files, written with pwrite, last; a nested agent and its orphan first seen together; per-process ASLR off). Owner decision 2026-12-15: fix the first three, accept the ASLR limit in the intent, one fresh final review; merge on PASS, and if it finds only MINORs, file them in AIM-2 and merge.
- Final review, hard-reviewer (fresh, 66b0513): PASS, no BLOCKER or MAJOR; 60,000-run model fuzz with 0 overcounts, exec and sustained-runaway probes on this kernel. 6 realistic MINOR (file cap before mtime ranking; nested agent's orphan after the agent exits; wall-clock window; Guardrail 13 test names; Design disk-skip list; a test patching `procfs._read`), filed in Plane AIM-2 per the owner decision; merged.
- Drift noted by review: the T2 commit fixed a wrong expectation in `tests/test_procfs.py` (comm with parentheses); the T1 commit added `antigravity` (the Antigravity desktop app) to the approved intent's agent list, now also in `CLAUDE.md`; flagged to the owner; the owner kept it (2026-12-15).

## Guardrails
1. Zombie or hidden counters counted twice -> `tests/test_attribution.py` (`test_hidden_process_counts_nothing_and_adds_nothing_later`, `test_hidden_then_readable_counts_only_growth_since_last_seen`), `tests/test_procfs.py` (`test_zombie_is_listed_with_hidden_threads`, `test_vanished_process_is_skipped_and_hidden_threads_read_none`)
2. Alert state lost on restart -> `tests/test_service.py` (`test_restart_does_not_resend_alerts`, `test_restart_does_not_resend_the_daily_alert`, `test_daily_total_is_read_from_the_log_on_start`), `tests/test_rules.py` (`test_restored_last_sent_holds_the_repeat_after_a_restart`, `test_restored_daily_sent_day_does_not_send_again`), `tests/test_store.py` (`test_sent_state_from_alert_log`)
3. Timer jitter inflating the rate; rate by nominal window -> `tests/test_rules.py` (`test_timer_jitter_does_not_inflate_the_rate`, `test_rate_divides_by_the_real_span`)
4. Fold-matching double counts (late fold, orphan, subreaper, competing folds, nested agent exit) -> `tests/test_attribution.py` (design removed, per-thread counters only: `test_reaped_child_is_never_counted_again`, `test_nested_agent_is_its_own_session_and_its_exit_adds_nothing_to_the_outer`)
5. Exited or new root threads mislabelled -> `tests/test_attribution.py` (`test_thread_exit_and_new_thread`, `test_dead_main_thread_keeps_counting_live_threads`)
6. Corrupt log lines or file names stopping every step -> `tests/test_store.py` (`test_corrupt_lines_and_names_are_skipped`), `tests/test_service.py` (`test_corrupt_log_does_not_stop_sampling`)
7. Pid reuse -> `tests/test_attribution.py` (`test_pid_reuse_is_a_new_process`)
8. Non-UTF-8 paths breaking send and sample rows -> `tests/test_procfs.py` (`test_non_utf8_paths_are_cleaned`), `tests/test_notify.py` (`test_unencodable_text_is_reported_not_raised`), `tests/test_service.py` (`test_undecodable_folder_name_does_not_lose_samples`)
9. Tests deleted by mistake in round 1 -> `tests/test_attribution.py` (restored: `test_first_snapshot_is_baseline`, `test_non_agent_processes_outside_sessions_are_ignored`, `test_session_info_exposes_root`, `test_counter_going_backwards_is_zero_not_negative`)
10. (T3) Loop catch-up bursts; report hours; ineffective IO priority; agent list in `CLAUDE.md` -> none: fixed in code and unit, checked by the T3 reviewer
11. Plan text out of date -> none: Design, Risks and Guardrails rewritten for per-thread counting
12. (R4) Exec from a non-main thread counted twice -> `tests/test_attribution.py` (`test_exec_from_a_non_main_thread_is_not_counted_twice`)
13. (R4) Background job whose shell exited never a member -> `tests/test_attribution.py` (`test_background_job_whose_shell_exited_joins_through_its_session`, `test_unrelated_process_in_a_foreign_session_does_not_join`)
14. (R4) Thread hidden at first sight arriving as a burst -> `tests/test_attribution.py` (`test_thread_hidden_at_first_sight_sets_a_baseline_when_it_shows`)
15. (R4) Alert files in fd order -> `tests/test_procfs.py` (`test_writable_files_largest_offset_first_without_touching_the_files`)
16. (R5) Exec missed with ASLR off -> none: a kernel setting (on here, `randomize_va_space=2`); the service logs a warning at start when it is off, README Limits says so
17. (R5) Pipeline partner joining through an agent-led group -> `tests/test_attribution.py` (`test_pipeline_partner_in_an_agent_led_group_does_not_join`): join by session id only
18. (R5) Masked addresses read as an exec -> `tests/test_procfs.py` (`test_masked_addresses_mean_no_image`), `tests/test_attribution.py` (`test_hidden_process_with_masked_addresses_is_not_taken_for_an_exec`)
19. (R5) Any read error read as gone -> `tests/test_procfs.py` (`test_unexpected_read_error_raises_instead_of_dropping_the_process`), `tests/test_service.py` (`test_incomplete_snapshot_skips_the_sample`)
20. (R5) Nested agent's orphan credited to the outer session -> `tests/test_attribution.py` (`test_orphan_in_a_session_shared_by_two_agent_sessions_joins_neither`)
21. (R5) `os.stat` on alert files can hang -> `tests/test_procfs.py` (`test_rank_files_recent_first_then_offset_and_a_hung_stat_does_not_block`): stat with a shared 2 s deadline in daemon threads
22. (R5 check) Exec into a briefly hidden program counted twice -> `tests/test_attribution.py` (`test_exec_into_a_program_hidden_for_a_while_is_still_noticed`): the last seen image is carried over a masked one
23. (R5 check) SQLite files ranked last by offset -> `tests/test_procfs.py` (`test_rank_files_recent_first_then_offset_and_a_hung_stat_does_not_block`): most recently modified first
24. (R5 check) Nested agent and orphan first seen together -> `tests/test_attribution.py` (`test_nested_agent_and_its_orphan_first_seen_together_join_neither_through_the_session`)
25. (R5 check) Per-process ASLR off -> none: owner accepted the limit (intent Outcome 1, README Limits)

## Result

1. PASS, `sdlc-check.py redgreen`: red on the merge base (exit 1), green on the branch.
2. PASS, 80 tests, 0 failed (`python3 -m unittest discover -s tests -q`); `compileall` clean; `quality.py check --base main`: no findings.
3. PASS, 10 agent sessions listed (claude ×3, codex ×2, hermes ×5), exit 0 (`evidence/2026-12-15-cli/once.txt`).
4. PASS, after 10 min of service: hermes 31 MB, claude 13 MB, codex 2 MB, all agents 46 MB of 972 MB disk (4.7 %), exit 0; `report 1999-01-01` prints "no data for 1999-01-01", exit 1; `report bad` exits 2 (`evidence/2026-12-15-cli/report.txt`, `report-missing.txt`).
5. PASS, active, 0 restarts, memory 10.2 MB, CPU 0.35 s over 626 s (0.06 %), own log 6.9 KB per 10 min (about 1 MB/day) (`evidence/2026-12-15-cli/service.txt`).
6. PASS, sender exit 0 and `alerts.jsonl` logged `"sent": true` (`evidence/2026-12-15-cli/test-alert.txt`); arrival in the CoS topic not seen by an agent: the owner confirms on Telegram.
7. PASS, README section "Use" names install, `once`, `report`, `test-alert`, settings and the log folder.
