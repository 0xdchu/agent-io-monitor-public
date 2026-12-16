status: verified # draft → planned → building → verified

# Plan: AIM-6 the id an agent left after its exec, the fuzz model in the repo, the uncounted share

Intent: `intent/2026-12-16-aim-6-exec-then-setsid.md` (approved 2026-12-16). Branch `aim-6-exec-setsid`.

## Files
1. `tests/test_attribution.py`, `tests/fuzz_model.py`, `tests/test_fuzz.py`: failing tests first; the AIM-5 scratch fuzz moved into the repo as a module with its accepted limits in its description (T1).
2. `agent_io_monitor/attribution.py`: the starting id of an agent session seen earlier as another process (T2).
3. `README.md`: the Limits line (T3).

## Design
Design: not needed: no new component, stored data or outside service. The changes are:
- **Starting id after an exec (Outcome 1).**
  - When a session `s` is first seen and its root process was in the previous snapshot, `born[s]` is the root's own session id at that previous sample, not its parent's. Otherwise it stays the parent's id (AIM-3).
  - Everything else about `born` is unchanged: read once, forgotten (None) when the id ends, and used by `_note_mixed` while the id is alive.
  - A process that stays in its id gets that id, which it already holds: nothing changes for it.
- **Fuzz model (Outcome 2).**
  - `tests/fuzz_model.py` is the AIM-5 scratch model. It is not collected by unittest (no `test_` prefix).
  - Its description lists the accepted limits.
  - `run(seed)` returns (wrong, uncounted, owned).
  - `python3 tests/fuzz_model.py [--repo DIR] SEEDS [FIRST]` prints the totals and the first five wrong seeds. `--repo` measures another checkout (main, or a scratch copy with one rule turned off).
  - `tests/test_fuzz.py` runs seeds 0-299 plus 15670 and 46636 and asserts no wrong credit, naming up to five failing seeds.
- **Uncounted share (Outcome 3).** Scratch copies with one AIM-5 rule turned off each, measured with `--repo` on 60,000 seeds. This is a measurement only; the results go in Result.

## Risks
- **The new starting id marks an id mixed that should stay open.** That loses writes, never credits them wrongly. Check: a control where a shell execs an agent and stays in its id, whose later orphans still join; the AIM-4 takeover tests.
- **The fuzz test is slow or flaky.** It is seeded and deterministic. Check: time it in Proof 2 and keep it under 5 s.
- **The model drifts from the Tracker's documented limits.** Check: its description names each limit, and the README is consistent.

Tests first: T1

## Tasks

### T1 (main) Failing tests and the fuzz model
- allow: `tests/test_attribution.py` `tests/fuzz_model.py` `tests/test_fuzz.py`
- check: `python3 -m py_compile tests/test_attribution.py tests/fuzz_model.py tests/test_fuzz.py`

### T2 (main) Starting id after an exec
- allow: `agent_io_monitor/attribution.py`
- forbid: `tests/test_attribution.py` `tests/fuzz_model.py` `tests/test_fuzz.py`
- check: `python3 -m unittest discover -s tests -q`

### T3 (main) README Limits
- allow: `README.md`
- forbid: `tests/test_attribution.py` `tests/fuzz_model.py` `tests/test_fuzz.py`
- check: `python3 -m unittest discover -s tests -q`

## Proof
1. The new tests fail on the merge base and pass on the branch. (O1, O2, O4) (redgreen: tests/test_attribution.py tests/test_fuzz.py; python3 -m unittest tests.test_attribution tests.test_fuzz -q)
2. Verify and quality:
   - `python3 -m unittest discover -s tests -q` and `python3 -m compileall -q agent_io_monitor tests` pass.
   - `tests.test_fuzz` alone runs in under 5 s.
   - `quality.py check --base main` has no finding.
   - `python3 -m agent_io_monitor once --seconds 10` exits 0. (O2)
3. Limits: the median of 100 samples on real snapshots stays under 5 ms.
4. Fuzz on 60,000 seeds, the branch against main: wrong credits and the uncounted share for each. For each AIM-5 rule turned off on the branch, the uncounted share and wrong credits. (O1, O3)
5. Mutations in a scratch copy, each caught by at least one test (O1, O2):
   - the new starting id never used;
   - the new starting id used also for a session first seen as an agent;
   - the new starting id not forgotten when its id ends;
   - the fuzz test that ignores the probe seeds.
6. README Limits (read the section) says an agent also counts as having been in the id its process was in before it became that agent. (O5)

## Guardrails
1. (AIM-5 fuzz) An agent that exec'd and left its id between samples -> `tests/test_attribution.py`, `tests/test_fuzz.py`

## Review log
- Code review, hard-reviewer (d5dde10): PASS, no BLOCKER or MAJOR. 8 MINOR: Result and Review log were empty at that commit (filled at 58d9464); the model's docstring said every accepted limit is in README (now: README or the AIM-1 to AIM-4 intents); README did not say a restart between the two samples forgets the earlier id (added). Filed in Plane AIM-8 per the owner rule: the previous id may have ended and been handed out again in the same interval (loss only); no test with a subreaper instead of init; no test pins that the parent's id is no longer marked for a process seen before its exec, nor the agent-to-agent and restart branches; the fuzz test's wall-clock assertion can fail under load; with execs during a listing, 2 seeds wrong only on the branch (out of scope, an older limit). Merged.

## Result

1. PASS, `sdlc-check.py redgreen`: red on the merge base (exit 1), green on the branch.
2. PASS, 212 tests, 0 failed; `compileall` clean; `tests.test_fuzz` alone 0.96 s; `quality.py check --base main`: no findings; `python3 -m agent_io_monitor once --seconds 10` exit 0.
3. PASS, 861 real processes: median 2.22 ms, max 2.60 ms over 100 samples, measured while four fuzz runs loaded the CPU (`scratchpad/aim5_bench.py`).
4. PASS, `tests/fuzz_model.py`, 60,000 seeds. Wrong credits: branch 0; main (ab647b3, AIM-5) 279 in 2 seeds; AIM-4 (7d69645) 7,859 in 278 seeds. Uncounted share of owned process-samples: branch 15.4%, AIM-5 15.4%, AIM-4 14.0%. Each AIM-5 rule turned off on the branch:
   - closing a taken-over id off: 8,087 wrong in 281 seeds, uncounted 15.4%;
   - the parent that started after its child off: 16 wrong in 6 seeds, uncounted 15.4%;
   - the child unsure of its parent (pid in the range, gone at the re-check or the same tick) off: 0 wrong, uncounted 14.0%.

   So all of AIM-5's extra uncounted share comes from the unsure-child rule, and in this model that rule prevents no wrong credit. Its unit probes (a pid handed out again within one listing) prove the case it guards is real, so the model may under-produce it. Nothing changed here (Outcome 3); noted in Plane AIM-7 for a decision.
5. PASS, mutations: the new starting id never used, used for a session first seen as an agent, taken from the current id, or not forgotten when its id ends: each caught. "The fuzz test without the probe seeds" passes on the branch by design. What it shows is that the probes are needed: seeds 0-299 alone give 0 wrong on main too, and only the probe seeds make Proof 1 red there.
6. PASS, README Limits: an agent counts as having been in the session it was started from or, when its process was seen before it became that agent, the session that process was in then.
