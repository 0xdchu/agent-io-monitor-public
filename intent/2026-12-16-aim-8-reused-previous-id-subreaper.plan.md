status: verified # draft → planned → building → verified

# Plan: AIM-8 a reused previous id, subreapers, the AIM-6 branches pinned, the fuzz test's time bound

Intent: `intent/2026-12-16-aim-8-reused-previous-id-subreaper.md` (approved 2026-12-16; Outcome 2 widened by the owner the same day). Branch `aim-8-followups`.

## Files
1. `tests/test_attribution.py`, `tests/test_fuzz.py`, `tests/fuzz_model.py`: the probe and controls first; the model's subreaper and widened limit; no wall-time assertion (T1).
2. `agent_io_monitor/attribution.py`: the previous id kept only when it was not reused (T2).
3. `README.md`: Limits (T3).

## Design
Design: not needed: no new component, stored data or outside service. The changes are:
- **Previous id (Outcome 1, rule as changed after code review 1).** In `_assign`, the previous id X of a process that became an agent is left out (starting id None) only when the process listed now with pid X was not listed at the previous sample and started after the agent's process (review 2: a leader the previous listing missed started before it). Otherwise X is used. The first version gated X on the AIM-3 `kept()` test; review 1 showed that unsafe (see Review log).
- **Model (Outcome 2).**
  - Half the seeds get a subreaper (started under init, own session, never exits). Terminal shells start under it, and an orphan goes to its nearest subreaper ancestor, else to init.
  - The oracle's leader limit is widened: an agent not yet listed when it execs takes with it every session id that it, or a non-agent process under it, leads.
- **Time bound (Outcome 4).** `tests/test_fuzz.py` drops the wall-time assertion; Proof 3 measures it.

## Risks
- **Dropping the previous id lets an agent's leftover process join another agent.**
  - The id is dropped only when a process the previous sample did not list now has pid X. Linux never hands out a pid still used as a session id, so session X had ended before that process got the number. Nothing the agent left in session X can still be there.
  - Check: the AIM-6 probes; review 1's case (X's leader unreadable at the re-check); X whose leader has exited; the fuzz.
- **The widened oracle limit hides a real wrong credit.**
  - It applies only to an agent the model never listed before its exec, and only to session ids led under it at that moment.
  - Check: the Greedy-tracker test still finds wrong credits; the 60,000-seed run is compared with main; the AIM-7 reviewer's later seeds are rerun.

Tests first: T1

## Tasks

### T1 (main) Probe, controls, the model's subreaper and widened limit, no wall-time assertion
- allow: `tests/test_attribution.py` `tests/test_fuzz.py` `tests/fuzz_model.py`
- check: `python3 -m py_compile tests/test_attribution.py tests/test_fuzz.py tests/fuzz_model.py`

### T2 (main) The previous id kept only when it was not reused
- allow: `agent_io_monitor/attribution.py`
- forbid: `tests/test_attribution.py` `tests/test_fuzz.py` `tests/fuzz_model.py`
- check: `python3 -m unittest discover -s tests -q`
- check: `python3 -m compileall -q agent_io_monitor tests`

### T3 (main) README Limits
- allow: `README.md`
- forbid: `tests/test_attribution.py` `tests/test_fuzz.py` `tests/fuzz_model.py`
- check: `python3 -m unittest discover -s tests -q`

## Proof
1. The probe fails on the merge base and passes on the branch. (O1, O5) (redgreen: tests/test_attribution.py; python3 -m unittest tests.test_attribution -q)
2. Verify and quality:
   - `python3 -m unittest discover -s tests -q` and `python3 -m compileall -q agent_io_monitor tests` pass.
   - `quality.py check --base main` has no finding.
   - `python3 -m agent_io_monitor once --seconds 10` exits 0.
3. Limits: the median of 100 samples on real snapshots stays under 5 ms; `tests.test_fuzz` measured under 5 s. (O4)
4. Fuzz, 60,000 seeds with the new model: 0 wrong on the branch; main for comparison; uncounted share recorded. The old model's seeds 60,000 to 299,999 rerun with the widened limit. (O2)
5. Mutations, each caught: (O1, O2, O3)
   - the previous id never dropped;
   - the first rule (the `kept()` gate);
   - dropped also when no process has pid X;
   - dropped whenever pid X is listed;
   - the start-time condition removed, or `>=` instead of `>`;
   - the previous id only when the parent is pid 1;
   - the parent's id used again for a process seen before its exec;
   - an agent-to-agent exec takes the parent's id.
6. README Limits (read the section) states the three new lines. (O6)

## Guardrails
1. (AIM-6 review MINOR 1) A previous id that ended and was handed out again marks the new session -> `tests/test_attribution.py`
2. (AIM-6 review MINOR 2) Only init as the reaper -> `tests/test_attribution.py`, `tests/fuzz_model.py`
3. (AIM-6 review MINOR 3) The AIM-6 branches without a test -> `tests/test_attribution.py`
4. (AIM-6 review MINOR 4) A wall-clock assertion in a unit test fails under load -> `tests/test_fuzz.py`
5. (AIM-8 code review 1 MAJOR) A previous id dropped while its session may still be alive (leader unreadable at the re-check, leader exited) -> `tests/test_attribution.py`
6. (AIM-8 code review 2 MINOR 1) A leader missed by the previous listing taken for a new process -> `tests/test_attribution.py`

## Review log
- Code review 1, hard-reviewer (Fable 5.2, ba82dc9): FAIL (FAIL 1 of T2).
  - MAJOR: the `kept()` gate dropped the mark when X's listed leader was unreadable at the re-check (or had exited with no holder at both samples), though X was still alive; `_lead` then recorded the leader again, and the process the agent left there joined the other agent (2000 MB to codex; main 0). The approved rule was unsafe. Owner approved the change: drop X only when its pid is now held by a process the previous sample did not list (proof that session X ended).
  - MINOR 2: the re-check and the unreadable-counter branch on the `born` path were unpinned; with the new rule they no longer apply, and tests now pin the leader unreadable at the re-check and the leader that has exited.
  - MINOR 3: the "4 wrong seeds on main" figure came from a draft model that drew a subreaper on every seed. The committed model draws it on odd seeds only, and gives 0 wrong on seeds 0 to 59,999 without the widening. Intent and Result corrected.
  - MINOR 4: the agent-to-agent test asserts the saved history, not bytes. Kept, with a comment: codex's own membership already marks that id, so no byte count tells the versions apart there.
- Code review 2, hard-reviewer (397ec3c): PASS, two MINORs.
  - MINOR 1: a leader the previous listing missed (forked behind the listing's cursor) was taken for a new process, so the mark was dropped and 2000 MB went to codex (main 0). Fixed with the reviewer's condition: the new holder of pid X must have started after the agent's process. A leader starts before every process in its session. Tests cover the missed leader and the same clock tick; the `>=` mutant is caught.
  - MINOR 2: Guardrails lacked review 1's MAJOR; added (5, 6).
- Code review 3 (recheck), hard-reviewer (1738bb9): PASS. MINOR: dropping the `now not in prev` clause passes all tests. Judged equivalent, so nothing is filed. A process that held pid X at the previous sample, while session X existed, was its leader, and a leader starts before every process in its session. It therefore always fails `now[1] > k[1]`, and the clause can only add marks (the safe direction). Kept as documentation of the proof.

## Result
1. PASS, redgreen: red on main (exit 1), green on the branch. On main code only the Outcome 1 probe fails. The subreaper, parent's-id, agent-to-agent, restart, held-id, unreadable-leader and exited-leader tests pass there, as controls should.
2. PASS: `python3 -m unittest discover -s tests -q` (238 tests), `compileall`, `quality.py check --base main` (no findings), `python3 -m agent_io_monitor once --seconds 10` (exit 0). One test fix inside T1 (586de07): the probe's fake re-check had left claude's new shell out, so the shell's id counted as reused.
3. PASS: median 1.92 ms, max 2.85 ms over 100 samples of 784 real processes; `tests.test_fuzz` 0.97 s (no longer asserted in the test).
4. PASS, fuzz with the new model (odd seeds have a subreaper; even seeds draw the same worlds as before, so the AIM-6 probe seeds keep their meaning):
   - seeds 0 to 59,999: branch 0 wrong, 3,464,830 of 24,562,789 owned process-samples uncounted (14.11%); main the same. The model does not produce the reused-previous-id case; the unit probe covers it.
   - Seeds 60,000 to 299,999 (Plane AIM-9 item 1: wrong credits on main): 1 wrong process-sample left, seed 93518, an agent first seen after its starter exited (an accepted README limit). The widened limit covers the other nine seeds.
   - The "previous id only when the parent is pid 1" version stays at 0 wrong on 52,500 seeds; the unit test catches it (Proof 5).
5. PASS, 100 of 105 mutations caught (`scratchpad/aim8_mut.py` and `aim8_start_mut.py`: the AIM-7 set plus 9 AIM-8 ones). Each AIM-8 mutant is caught: never dropped, the first rule (the `kept()` gate), dropped also when no process has pid X, dropped whenever pid X is listed, the start-time condition removed or `>=`, only when the parent is pid 1, the parent's id for a process seen before its exec, the parent's id for an agent-to-agent exec. The 5 survivors are the AIM-7 ones: two judged equivalent in AIM-5, three old AIM-4 `born` mutants (Plane AIM-9 item 3).
6. PASS: README Limits has the three new lines (a previous id whose number a process started after the agent's, and not seen before, holds; an agent first seen as an agent takes the ids led under it; after a restart between the two samples a process left in the earlier id may be counted for that id's agent).
