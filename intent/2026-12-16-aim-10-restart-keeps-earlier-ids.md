---
status: shipped (PR #10)   # draft → approved → planned → building → verified → shipped (PR #n)
---
# Keep the earlier session ids over a service restart
Plane AIM-10. Owner decision 2026-12-16 (during AIM-8): the restart gap gets its own ticket. Owner 2026-12-16: "intent AIM 10". The parent intents are `2026-12-15-agent-write-monitor.md` and the AIM-2 to AIM-9 intents in `intent/`. Thresholds, the agent list, the log format and the alert text do not change. The state file gains one optional key (Outcome 1); every other key keeps its format.

## Problem
- Since AIM-6, when a process seen at one sample in session id X is an agent at the next, X counts as an id that agent has been in. A process it left in X then joins no other agent through X.
- The service keeps the last listing only in memory. When it restarts between those two samples, the agent counts as first seen, and the rule is lost.
- Probe (AIM-8 test `test_restart_between_the_two_samples_forgets_the_earlier_id`):
  - codex 2 leads session 2, and process 3 is in session 2;
  - the service restarts;
  - 3 execs claude, leaves 8 in session 2 and calls `setsid()`;
  - after the restart, 8's 2000 MB are credited to codex.
- The service restarts on every update of the monitor (`systemctl --user restart`). Today it also stops without running any code: it has no handler for SIGTERM.

## Outcome
1. **The last listing is saved when the service stops.**
   - On SIGTERM, which `systemctl stop` and `restart` send, the service writes the state file once more, adding the session id of each process in its last successful listing. The key is `listed`, a list of `[pid, start, sid]`.
   - The file is written as today: whole, mode 0600, renamed over the old one, tagged with the boot id. Nothing more is written while the service samples.
   - Only process ids, start times and session ids are saved; no command lines and no paths.
2. **The first sample after a start in the same boot uses it.**
   - For that one sample, `listed` stands in for the earlier sample in the AIM-6 rule, and in AIM-8's proof that X ended: a process now holding pid X, absent from `listed`, started after the agent's process.
   - It is not used for anything else: not for byte counts (no burst after a long stop), not for takeovers, not for leader records.
   - Probe: in the restart case above, run through the service with a stop and a start, 0 is credited to codex.
3. **Old and broken files.**
   - A state file without `listed` (written by an older version, or by a crash) loads as today.
   - A `listed` that is not a list of three integers per entry, or that has more than 4,194,304 entries, makes the file malformed: it starts empty with one warning, as today.
   - A file from another boot is ignored, as today.
4. **What stays a limit.**
   - A crash, `kill -9`, an out-of-memory kill or a power loss saves nothing, so the rule is lost as today.
   - README Limits says this, and that a clean stop or restart keeps it.
5. **Tests.**
   - The probe (Outcome 2) fails on main (f0e7b27).
   - Each other branch has a test: the save on SIGTERM, the old file, the malformed list, another boot, and a first sample that fails (the saved listing waits for the next one).
   - The AIM-8 restart test stays and now names the crash case.
   - The AIM-2 to AIM-9 tests still pass.
6. **README.** The state-file and Limits lines say what is kept over a clean stop and what a crash loses.

## Constraints
- Python 3 standard library only; no new dependency; read-only toward agents.
- `seen` and `boot` keep their format; `listed` is optional both ways. An older version reading a new file ignores it, and a new version reading an old file goes on without it.
- No write while sampling beyond today's: the one extra write happens at stop. That is about 20 KB with about 850 processes.

## Coverage
- Who: the owner (restarts the service, reads alerts); systemd (sends SIGTERM); the monitor service.
- Trigger: SIGTERM; the first successful sample after a start.
- Main path: SIGTERM, then the loop ends, the state file is written with `listed`, and the process exits. At the next start in the same boot: load the state file, take the first sample with `listed` as the earlier sample for the AIM-6 rule, then drop `listed` from memory.
- Branches and failures:
  - SIGTERM during a step: that step ends. The listing saved is the last one the tracker took in, never a half-taken one.
  - The write at stop fails (disk full, permission): one log line; the process still exits; the next start goes on without `listed`.
  - Crash or kill without SIGTERM: no `listed`, as today (Outcome 4).
  - Old file, malformed file, another boot: Outcome 3.
  - The first sample after the start fails: `listed` waits for the first successful one.
  - A long stop: `listed` is still exact, since processes are keyed by pid and start time; the AIM-8 proof keeps a reused number from being marked.
- Business rules: when unsure, a process joins no agent session (a missed write is preferred to a write credited to the wrong agent), as in AIM-2 to AIM-9.
- Data and states: one optional key in `sessions.json`, written only at stop, read once at start, and gone from the file at the next save.
- Security and privacy: the file stays 0600 in the owner's state folder; it holds process ids, start times and session ids only.
- UI states: N/A: no screen; CLI output and alert text unchanged.
- Limits:
  - The save at stop takes well under the 90 s that systemd waits.
  - Attribution stays under 5 ms per sample (median of 100 samples), measured once and recorded in the plan's Result.
  - The fuzz unit test is measured as in AIM-8.

Flow: not needed: one save at stop and one read at start, inside the existing service; each branch above is a unit test case.
Usability: not needed: no screen; the only visible change is README lines.

## Out of scope
- Takeovers (an exec into an agent) across a restart: README Limits already says the service forgets them. `listed` could carry the agent name for that later; a separate ticket if wanted.
- Saving the listing while sampling, which covers crashes too: it would write the state file nearly every minute.

## Open questions
None.
