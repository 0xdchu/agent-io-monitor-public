---
status: shipped (PR #11) # draft → approved → planned → building → verified → shipped (PR #n)
---
# Close the five gaps the AIM-10 review left in the restart listing
Plane AIM-11. Filed from the AIM-10 hard review (PASS, PR #10), owner rule: leftover MINORs go to a new ticket. Owner 2026-12-16: "intent AIM 11". The parent intents are `2026-12-15-agent-write-monitor.md` and the AIM-2 to AIM-10 intents in `intent/`. Thresholds, the agent list, the log format and the alert text do not change. One limit changes: the cap on the state file (Outcome 4) is in bytes instead of entries; it needs the owner's approval.

## Problem
These five gaps were found in the AIM-10 review:
1. **SIGTERM during the first load.** The service sets its boot id before it has restored the state file. A SIGTERM in that window (about 0.2 ms) makes the stop save overwrite `sessions.json` with an empty `seen` and `listed`. Before AIM-10 the file survived. `install.sh` runs `enable --now` and then `restart` right away.
2. **Clearing of the saved listing.** Removing `self._listed = {}` after the first update passes every test. The "first update only" rule rests on `if prev else`, so a first sample that lists no process would make the saved listing stand in again at the second.
3. **Second SIGTERM during the stop save.** It aborts the save. `SystemExit` passes `except Exception`. The old file stays whole, so the outcome is the same as a crash.
4. **Size cap checked too late.** `load_sessions` checks the 4,194,304-entry cap only after `json.loads` has parsed the whole file. Parsing costs about 8 times the file's size in memory (measured: 3.1 MB → 35 MB peak, 12.2 MB → 106 MB). Under `MemoryMax=100M`, a file that large would get the service OOM-killed at every start instead of starting empty. The `<` vs `<=` boundary is untested.
5. **Test gaps.**
   - The SIGTERM test uses a fake Monitor and does not check the exit code.
   - No test interrupts a real step.
   - The fuzz never calls `restore()` or `listing()`.

## Outcome
1. **A stop during the first load leaves the file alone.**
   - The boot id counts as known only once the load has finished: restored, ignored (another boot, no file) or refused (malformed, with its one warning).
   - A SIGTERM before that point writes nothing.
   - Probe: SIGTERM raised inside the load (test seam), then the stop. The file is byte-for-byte the one before. It fails on main.
2. **The saved listing stands in for the first update only, whatever it lists.**
   - The rule checks "no earlier sample" (`prev is None`), not "earlier sample empty".
   - The saved listing is released after the first update.
   - Probe: a first sample with no process, then a second where the AIM-10 restart case happens. The saved listing is not used; the result is the same as after a crash. It passes on main (the clearing already holds it there); together with a test that the listing is released after the first update, it catches the mutant that drops the clearing (owner-approved correction 2026-12-16: the draft said it fails on main).
3. **The stop save cannot be cut short by a second SIGTERM.**
   - SIGTERM is ignored from the moment the loop has ended until the process exits.
   - systemd still ends a stuck save with SIGKILL after its 90 s.
4. **The state file is refused before it is parsed when it is too big.**
   - A `sessions.json` over 4 MiB (4,194,304 bytes) is malformed: it starts empty with one warning, as today, without reading the file into memory. That size is about 135,000 listed processes, against 15.6 KB for 779 today; parsing it peaks well under `MemoryMax`, measured in the plan.
   - The entry cap goes: the byte cap bounds it.
   - At stop, when the file with `listed` would be over the cap, it is written without `listed`, with one log line. So the service never writes a file it would refuse because of the listing.
   - Tests: exactly 4 MiB loads; one byte more is refused.
5. **Tests.**
   - The SIGTERM test checks exit code 0.
   - A test sends SIGTERM in the middle of a real Monitor step and checks that the saved listing is the last whole one.
   - The fuzz model gains a restart: in some seeds, at one random sample, the Tracker is replaced by a new one restored from `export()` and `listing()`, as the service does at a clean stop.
   - The 60,000-seed fuzz stays at 0 wrong. The accepted set may grow only by the README limit "takeovers are forgotten over a restart". Any other wrong credit is a bug: the work stops and goes to the owner.
   - `tests.test_fuzz` stays near 1 s.
6. **README.**
   - The `sessions.json` line names the 4 MiB cap.
   - Limits gains no new line unless the fuzz shows one (Outcome 5).

## Constraints
- Python 3 standard library only; no new dependency; read-only toward agents.
- `boot`, `seen` and `listed` keep their format, and old files load as today.
- No write while sampling beyond today's.

## Coverage
- Who: the owner (installs, restarts); systemd (SIGTERM, SIGKILL after 90 s); the monitor service.
- Trigger: SIGTERM at any point (before the first load, during it, during a step, during the stop save); the first and second samples after a start.
- Main path: unchanged from AIM-10. Stop: the loop ends, SIGTERM is ignored, and the file is saved with `listed`. Start: the file is size-checked, loaded, and used at the first update only.
- Branches and failures:
  - SIGTERM before or during the load: nothing written (Outcome 1).
  - A second SIGTERM during the save: ignored (Outcome 3).
  - A file over the cap: refused unread, one warning. A save at stop that would pass the cap drops `listed`, with one log line (Outcome 4).
  - An empty first sample (Outcome 2).
- Business rules: when unsure, a process joins no agent session, as in AIM-2 to AIM-10.
- Data and states: `sessions.json` is unchanged in shape; the limit is now 4 MiB on the file instead of 4,194,304 listed entries.
- Security and privacy: unchanged (0600, ids and start times only).
- UI states: N/A: no screen.
- Limits:
  - Attribution stays under 5 ms per sample (median of 100).
  - The peak memory of loading a file at the cap is measured and recorded in the plan's Result.

Flow: not needed: signal handling and one size check inside the existing service; each branch is a unit test case.
Usability: not needed: no screen.

## Out of scope
- Takeovers across a restart (AIM-10 out of scope; README limit).
- A size cap on the `samples-*.jsonl` logs.
- Ctrl-C (SIGINT) during the stop save in a manual run.

## Open questions
None.
