status: verified # draft → planned → building → verified

# Plan: AIM-10 keep the earlier session ids over a service restart

Intent: `intent/2026-12-16-aim-10-restart-keeps-earlier-ids.md` (approved 2026-12-16). Branch `aim-10-restart-ids`. HARD (state file format): main session builds, hard-reviewer reviews.

## Files
1. `tests/test_attribution.py`, `tests/test_service.py`, `tests/test_store.py`, `tests/test_main.py`: failing tests first (T1).
2. `agent_io_monitor/attribution.py`, `agent_io_monitor/store.py`, `agent_io_monitor/service.py`, `agent_io_monitor/__main__.py`: save at stop, load and use once (T2).
3. `README.md`: state file and Limits (T3).

## Design
Design: not needed: no new component or outside service. The data change is one optional key, described here:
- **`sessions.json`:** `{"boot", "seen", "listed"?}`. `listed` is `[[pid, start, sid], ...]`, sorted, at most 4,194,304 entries, three integers each. It is written only at stop. The next save, which comes at the first sample after a start, writes the file without it.
- **Tracker:**
  - `restore(seen, listed=None)` keeps `listed` as a dict `(pid, start) -> sid` until the first update.
  - In that update, when there is no earlier snapshot, it stands in for `prev` in the starting-id rule only: `x = listed[k]`, and the AIM-8 proof uses `now not in listed`. It is then dropped.
  - `listing()` returns the last snapshot as `[[pid, start, sid]]`, or the pending `listed` when no update has run yet.
- **Monitor:**
  - `_load_sessions` passes `data.get("listed")`.
  - `save_on_stop()` writes the save data plus `listed`, logs one line on failure and never raises.
- **`__main__`:** `cmd_run` installs a SIGTERM handler that raises `SystemExit`, then runs `run_loop` inside `try/finally: m.save_on_stop()`. `run_loop` catches only `Exception`, so `SystemExit` ends it.

## Risks
- **SIGTERM inside a step leaves the tracker half-updated.** The tracker's `prev` is only replaced after a full assignment, so the listing saved is a whole one. Check: a test stops during a step.
- **A saved listing from long ago marks a wrong id.** Processes are keyed by pid and start time, so an entry only matches the same process. A number reused since then is caught by the AIM-8 proof. Check: the reused-number test after a restart.
- **The bigger file breaks an old reader, or an old file breaks the new one.** The key is optional both ways. Check: the old-file test; the old loader ignores unknown keys (it checks only `boot` and `seen`).

Tests first: T1

## Tasks

### T1 (main) Failing tests
- allow: `tests/test_attribution.py` `tests/test_service.py` `tests/test_store.py` `tests/test_main.py`
- check: `python3 -m py_compile tests/test_attribution.py tests/test_service.py tests/test_store.py tests/test_main.py`

### T2 (main) Save at stop, load, use once
- allow: `agent_io_monitor/attribution.py` `agent_io_monitor/store.py` `agent_io_monitor/service.py` `agent_io_monitor/__main__.py`
- forbid: `tests/test_attribution.py` `tests/test_service.py` `tests/test_store.py` `tests/test_main.py`
- check: `python3 -m unittest discover -s tests -q`
- check: `python3 -m compileall -q agent_io_monitor tests`

### T3 (main) README
- allow: `README.md`
- forbid: `tests/test_attribution.py` `tests/test_service.py` `tests/test_store.py` `tests/test_main.py`
- check: `python3 -m unittest discover -s tests -q`

## Proof
1. The new tests fail on the merge base and pass on the branch. (O1, O2, O3, O5) (redgreen: tests/test_attribution.py tests/test_service.py tests/test_store.py tests/test_main.py; python3 -m unittest tests.test_attribution tests.test_service tests.test_store tests.test_main -q)
2. Verify and quality:
   - `python3 -m unittest discover -s tests -q` and `python3 -m compileall -q agent_io_monitor tests` pass.
   - `quality.py check --base main` has no finding.
   - `python3 -m agent_io_monitor once --seconds 10` exits 0.
3. Live: `systemctl --user restart agent-io-monitor` on the branch. The state file then holds `listed` (about one entry per process, mode 0600), and the service logs no error. At the first sample after the start, the file is written without it. (O1, O2)
4. Limits: the median of 100 samples stays under 5 ms; the save at stop is timed with about 850 processes; `tests.test_fuzz` measured; fuzz 60,000 seeds 0 wrong, as main.
5. Mutations, each caught unless marked equivalent: (O1, O2, O3)
   - `listed` not saved at stop; not loaded; used in every update, not only the first;
   - `listing()` always or never from the listing still pending (the half-taken case);
   - the store check dropped; the length unchecked; any int-like accepted;
   - the SIGTERM handler not installed; the save not in `finally`; the save raising on failure; the boot check at stop dropped;
   - equivalent: loading the file at a stop before the first sample (it only rewrites what the file holds; a file from another boot or a bad one is ignored at the next start either way);
   - equivalent: the AIM-8 proof against `prev` only (`now in earlier` means the process holding pid X was listed at both samples, so it leads session X and started before k, and `now[1] > k[1]` already keeps the id);
   - "used for byte counts" is not a mutant: nothing in the byte path reads the listing.
6. README (read): the state-file line names `listed`; Limits says a clean stop keeps the rule and a crash loses it. (O4, O6)

## Guardrails
1. (AIM-8 Outcome 3) A restart between two samples forgets the earlier id -> `tests/test_service.py`, `tests/test_attribution.py`
2. (AIM-10) A new optional state key breaks an old or a new reader -> `tests/test_store.py`, `tests/test_service.py`
3. (AIM-10) The service dies on SIGTERM without its last save -> `tests/test_main.py`

## Review log
- Review 1 (hard-reviewer, Fable 5.2, head fddfbed): PASS, no BLOCKER or MAJOR; 5 MINORs (a SIGTERM inside the first load overwrites the file with an empty one; `_listed` clearing untested; a second SIGTERM aborts the stop save; the size cap is checked after `json.loads`; the SIGTERM test does not assert the exit code and the fuzz never restores a listing). Filed as a new ticket.

## Result
1. PASS: redgreen PASS (the new tests fail on main and pass on the branch).
2. PASS: 257 tests OK, compileall OK, quality no finding, `once --seconds 10` exit 0.
3. PASS (live, branch code in the service): after a restart the file held `boot`, `listed`, `seen`; 779 entries, mode 0600, 15,595 bytes; the restart took 0.01 s; at the first sample after the start the file was written with `boot` and `seen` only; no error in the journal.
4. PASS: median 1.85 ms, max 3.28 ms over 100 samples with 779 processes; `tests.test_fuzz` 0.98 s; fuzz 60,000 seeds 0 wrong, 3,464,830 of 24,562,789 uncounted (as main).
5. PASS: 12 AIM-10 mutants caught, 2 equivalent (above); the earlier set 98 caught, the 5 known equivalents survive.
6. PASS: README Limits and the `sessions.json` line updated.
Found by the mutations: the load at a stop before the first sample was redundant and is gone; a test now proves that without a boot id the stop writes nothing.
