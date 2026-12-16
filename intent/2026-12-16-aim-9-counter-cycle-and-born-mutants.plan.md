status: verified # draft → planned → building → verified

# Plan: AIM-9 a full pid-counter cycle, the old `born` mutants

Intent: `intent/2026-12-16-aim-9-counter-cycle-and-born-mutants.md` (approved 2026-12-16). Branch `aim-9-followups`. EASY (text only, owner-approved: no reviewer).

## Files
1. `README.md`: Limits, the counter cycle (T1).
2. `agent_io_monitor/attribution.py`: a comment at `born`, no code change (T1).

## Design
Design: not needed: no runtime change; one README sentence and one code comment.

## Risks
- **A comment edit changes code by mistake.** Check: the diff of `attribution.py` holds only comment lines, and all tests and the fuzz give main's numbers.

Tests first: not needed: no behaviour changes, so no test can fail first (the Proof checks that none changes)

## Tasks

### T1 (main) README line and `born` comment
- allow: `README.md` `agent_io_monitor/attribution.py`
- check: `python3 -m unittest discover -s tests -q`
- check: `python3 -m compileall -q agent_io_monitor tests`

## Proof
1. `python3 -m unittest discover -s tests -q` and `compileall` pass; `quality.py check --base main` has no finding. (O3)
2. `git diff main -- agent_io_monitor/attribution.py` holds only comment lines. (O2)
3. Fuzz, 60,000 seeds: 0 wrong, the same numbers as main; each `born` mutant the same. (O2, O3)
4. README Limits (read the section) states the counter cycle for a leader that exits right after a listing. (O1)

## Guardrails
1. (AIM-7 review MINOR 3) A full counter cycle between two samples -> `README.md` (accepted limit)
2. (AIM-7 mutation run) Three `born` mutants survive -> `agent_io_monitor/attribution.py` (judged equivalent, comment)

## Review log
- EASY, no reviewer (owner approval 2026-12-16).

## Result
1. PASS: 238 tests, `compileall`, `quality.py check --base main` (no findings).
2. PASS: the `attribution.py` diff is comment lines only (the `born` line keeps its type and value; its end-of-line comment moved above it).
3. PASS, fuzz seeds 0 to 59,999: 0 wrong, 3,464,830 of 24,562,789 owned process-samples uncounted, as main. The three mutants are "starting id from the current parent" (`if True`), "born filled in later" (`if self.born.get(s) is None`) and "born dropped when its id ends". Each gives exactly these numbers too.
4. PASS: README Limits says that more than `pid_max` pids between two samples also go unnoticed for a leader that exits right after a listing. It gives this machine's rate (about 2 pids a second, against about 70,000 a second for a turn within one sample).
