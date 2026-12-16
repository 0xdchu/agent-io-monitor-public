---
status: verified # draft → planned → building → verified
---
# Plan: AIM-11 close the five gaps the AIM-10 review left in the restart listing

Intent: `intent/2026-12-16-aim-11-restart-minors.md` (approved 2026-12-16; Outcome 2's probe line corrected with the owner's approval the same day). Branch `aim-11-restart-minors`. HARD (state file limit and signal handling of the service): main session builds, hard-reviewer reviews.

## Files
1. `tests/test_attribution.py`, `tests/test_service.py`, `tests/test_store.py`, `tests/test_main.py`, `tests/fuzz_model.py`, `tests/test_fuzz.py`: failing tests first, and the fuzz restart (T1).
2. `agent_io_monitor/attribution.py`, `agent_io_monitor/store.py`, `agent_io_monitor/service.py`, `agent_io_monitor/__main__.py`: the fixes (T2).
3. `README.md`: the cap in the state-file line (T3).

## Design
Design: not needed: no new component; each fix is a few lines in an existing function:
- **Load (O1):** `_load_sessions` reads the boot id into a local variable and sets `self.boot` only after the load has finished: restored, ignored or refused. A `SystemExit` raised inside the load skips that assignment, so `save_on_stop` sees no boot and writes nothing.
- **First update (O2):** `earlier = ... if prev is not None else self._listed`. The clearing after the first update stays and frees the memory.
- **Stop (O3):** the SIGTERM handler's first line ignores SIGTERM (review 1 MINOR 2), and `cmd_run`'s `finally` does the same before `m.save_on_stop()` for any other exit.
- **Cap (O4):**
  - `store.MAX_SESSIONS_BYTES = 4 * 1024 * 1024` replaces `MAX_LISTED`. `load_sessions` reads at most cap + 1 bytes; when it got more than the cap, it raises `ValueError` without parsing.
  - `Store.encode_sessions(data) -> bytes` is the one serializer, used by `save_sessions` and by `save_on_stop`. When the bytes with `listed` are over the cap, `save_on_stop` saves without `listed` and logs one line.
- **Fuzz (O5):** `run(seed, ...)` restarts in every seed divisible by 3. At one sample drawn from a separate generator (`random.Random(seed * 7919 + 1)`), so the world's own draws are unchanged, after that sample the tracker is replaced by `Tracker()`, then `restore(t.export(), t.listing())`. If wrong credits appear, the oracle may accept only those a forgotten takeover explains (README limit); anything else stops the work for the owner.

## Risks
- **The local boot variable hides a boot set by an earlier load.** The load runs once (`loaded`), so there is none.
- **SIG_IGN leaves a stuck save unkillable.** SIGKILL still ends it after systemd's 90 s.
- **A huge file is read into memory before the check.** The read is bounded: at most cap + 1 bytes.
- **The fuzz restart changes the seed worlds.** The restart point comes from a separate `random.Random(seed)` derived stream, so the world's draws are unchanged. Check: the non-restart seeds give main's figures.

Tests first: T1

## Tasks

### T1 (main) Failing tests, fuzz restart
- allow: `tests/test_attribution.py` `tests/test_service.py` `tests/test_store.py` `tests/test_main.py` `tests/fuzz_model.py` `tests/test_fuzz.py`
- check: `python3 -m py_compile tests/test_attribution.py tests/test_service.py tests/test_store.py tests/test_main.py tests/fuzz_model.py tests/test_fuzz.py`

### T2 (main) The fixes
- allow: `agent_io_monitor/attribution.py` `agent_io_monitor/store.py` `agent_io_monitor/service.py` `agent_io_monitor/__main__.py`
- forbid: `tests/test_attribution.py` `tests/test_service.py` `tests/test_store.py` `tests/test_main.py` `tests/fuzz_model.py` `tests/test_fuzz.py`
- check: `python3 -m unittest discover -s tests -q`
- check: `python3 -m compileall -q agent_io_monitor tests`

### T3 (main) README
- allow: `README.md`
- forbid: `tests/test_attribution.py` `tests/test_service.py` `tests/test_store.py` `tests/test_main.py` `tests/fuzz_model.py` `tests/test_fuzz.py`
- check: `python3 -m unittest discover -s tests -q`

## Proof
1. The new tests fail on the merge base and pass on the branch. (O1, O3, O4) (redgreen: tests/test_service.py tests/test_store.py tests/test_main.py; python3 -m unittest tests.test_service tests.test_store tests.test_main -q)
2. Verify and quality:
   - `python3 -m unittest discover -s tests -q` and `python3 -m compileall -q agent_io_monitor tests` pass.
   - `quality.py check --base main` has no finding.
   - `python3 -m agent_io_monitor once --seconds 10` exits 0.
3. Limits: the median of 100 samples stays under 5 ms. The peak memory of loading a file at the cap is measured. `tests.test_fuzz` is timed. The fuzz over 60,000 seeds, restart seeds included, has 0 wrong, or only the accepted limit with its figures. (O4, O5)
4. Live: `systemctl --user restart agent-io-monitor` on the branch. The file then holds `listed`, the service logs no error, and the first sample drops `listed`. (O1, O3)
5. Mutations, each caught unless shown to be equivalent: (O1, O2, O3, O4, O5)
   - `self.boot` set before the load;
   - the clearing dropped (alone, and with `if prev` back); `if prev` back alone (equivalent: the clearing holds it);
   - SIGTERM not ignored at stop;
   - the size check dropped, `>=` instead of `>`, checked after the parse, the whole file read, the cap changed;
   - listed kept over the cap; `<` instead of `<=` at stop;
   - the exit code changed; the handler not ignoring SIGTERM; a failed load leaving no boot id;
   - the fuzz oracle wide again; takeovers never noted;
   - the fuzz restart switched off;
   - the AIM-10 set and the earlier set rerun, with patterns moved to the new code.
6. README (read): the state-file line names the 4 MiB cap. (O6)

## Guardrails
1. (AIM-11) A SIGTERM before the load has finished overwrites the state file -> `tests/test_service.py`
2. (AIM-11) An oversized state file is parsed before its size is checked -> `tests/test_store.py`
3. (AIM-11) The restart path has no fuzz -> `tests/test_fuzz.py`
4. (AIM-11 review 1) The fuzz's accepted limit at a restart grows wider than README's and hides a wrong credit -> `tests/test_fuzz.py`

## Review log
- Review 1 (hard-reviewer, Fable 5.2, head d958247): FAIL.
  - MAJOR: the fuzz's `forget_takeovers` re-granted every live agent, wider than the README limit; a restore that drops `seen` showed 80 wrong instead of 5,627. Fixed: the world notes each exec of a listed process (`takeovers`) and re-grants only those at a restart, with `captured.clear()` for an exec while stopped. `RESTART_PROBES` and a test prove the fuzz sees a restore that forgets the history; `TAKEOVER_PROBES` prove the accepted limit is needed.
  - MINOR 2 (a second SIGTERM before the `finally`): the handler's first line now ignores SIGTERM; tested.
  - MINOR 4 (a load whose warning raises left no boot id): the load starts empty and the boot id is set; tested.
  - MINOR 5 (a test left SIGTERM ignored): its handler is restored.
  - MINOR 6 (README "not read", plan "stats"): reworded.
  - MINOR 3 (a hand-made file of `{}` objects under the cap peaks at 128 MB): left for a new ticket; only the owner can write the file.

- Review 2 (hard-reviewer, Fable 5.2, head 4c85fab): PASS, no BLOCKER or MAJOR.
  - Fixed after it, as docs only: MINOR 1 (README now names the window from the last sample before the stop to the first after the start; that window is the takeover the restart forgets); MINOR 2 (guardrail 4 added); the `finally` comment no longer over-claims (MINOR 4).
  - Left for a new ticket: MINOR 3 (a hand-made file of `[]` or `{}` objects under the cap peaks at 127 MB), MINOR 4 (SIGINT and SIGTERM together skip the save, as on main), MINOR 5 (`seen` alone over 4 MiB, about 40,000 live session ids, is written and then refused at the next start).

## Result
1. PASS: redgreen, red on the merge base (exit 1), green on the branch.
2. PASS: 274 tests, compileall, `quality.py check --base main` (no findings), `once --seconds 10` exit 0.
3. PASS:
   - Timing: median 1.87 ms, max 2.25 ms over 100 samples with 784 processes.
   - Memory: a file at the cap (4,194,251 bytes, 144,627 entries) peaks at 59 MB in load and restore, from 13 MB, under `MemoryMax=100M`.
   - `tests.test_fuzz`: 1.1 s.
   - Fuzz 60,000 seeds with a clean restart in every seed divisible by 3: 0 wrong; 4,568,772 of 24,562,789 owned process-samples uncounted. With the restart off: 0 wrong, 3,464,830 uncounted, exactly main's figure.
   - Without the accepted limit, the restart seeds gave 2,005 wrong in 72 seeds, each crediting an agent whose takeover the service forgot: recorded before the stop, or an exec while it was stopped (traced on seeds 1074, 2790, 12462 and 27642; review 1 confirmed all 2,005 vanish under the narrow oracle).
   - The fuzz accepts only that limit (README: "The service forgets these takeovers on a restart", now also naming an exec while stopped).
   - It sees a restore that forgets the history (restart probes 1338, 1365). It does not show whether the restart keeps the earlier id; the unit tests prove that (`exec_then_setsid`, stop against crash).
4. PASS (live, after the review 1 fixes): after a stop the file held `boot`, `listed`, `seen`; 782 entries, mode 0600, 15,614 bytes. After the start, the first sample wrote `boot` and `seen` only; no error or warning in the journal.
5. PASS:
   - AIM-11 set: 17 caught; "if prev back" is equivalent.
   - The bounded read, the exact cap at stop, the fuzz restart, the `finally`'s SIG_IGN and the takeover noting first survived; each got a test and is now caught.
   - AIM-10 set: 11 caught, its 2 known equivalents survive.
   - Earlier set: 98 caught, the 5 known equivalents survive.
6. PASS: README names the 4 MiB cap, what a bigger file and a stop over the cap do, and a takeover between the last sample before a stop and the first after the start.
