---
status: verified # draft → planned → building → verified
---
# Plan: AIM-17 installer, close the five gaps the AIM-16 review left

Intent: `intent/2026-12-16-aim-17-installer-minors.md` (approved 2026-12-16). Branch `aim-17-installer-minors`. MEDIUM (installer): main session builds (small, two files), reviewer (Opus 5.5) reviews.

## Files
1. `tests/test_install.py`: runs `install.sh` from throwaway checkouts with a temporary home and a stand-in `systemctl` (T1).
2. `install.sh`: the fixes (T2).
3. `README.md`: the install line; `evidence/2026-12-16-aim-17-install/`: the live messages (T3).

## Design
Design: not needed: one script, the same steps; what changes is where it learns the current folder:
- **Current folder (O1):** asked from systemd, `systemctl --user show agent-io-monitor.service -p LoadState -p NeedDaemonReload -p WorkingDirectory`, which applies drop-ins, spacing, `%` specifiers and escapes (proven on this machine, see Result). Its value is decoded only for systemd's own markers: a leading `!` (systemd's spelling of the `-` prefix) is dropped, `~` alone is the home folder (plain comparison, no pattern replacement, so an `&` in the home path is literal).
  - Fresh install: `show` fails or says `LoadState=not-found`, and no unit file is in `~/.config/systemd/user/`.
  - Cannot tell (exit 1 unless `--move`, the reason named): `show` fails or says not-found while the unit file exists; any other LoadState; `NeedDaemonReload=yes` (the message suggests `systemctl --user daemon-reload`); an empty WorkingDirectory.
- **Symlinks (O3):** the current folder is resolved with `realpath` when it exists; when it does not, it counts as another folder ("no longer exists").
- **After writing (O1, drop-ins):** after `daemon-reload` and before `enable`/`restart`, `show -p WorkingDirectory` must give this checkout. Otherwise a drop-in still sets another folder: exit 1, the drop-in paths named, the service not restarted (its effective folder is unchanged, so the running service is untouched).
- **Names (O2):** a path ending in a space is refused, beside the control-character and backslash rules (a tab is a control character).
- **Tests (O4):** the stand-in `systemctl` logs each call; for `show` it prints a canned answer when the test gives one, otherwise it derives LoadState and WorkingDirectory from the installed unit and its drop-ins (last assignment wins, spaces around `=` allowed, `%%` and `%h` decoded), which is what the real-systemd probes showed.

## Risks
- **A stale `show` for a running service** after a hand edit: `NeedDaemonReload=yes` makes it "cannot tell". Proven: an inactive unit is re-read from disk at each `show`, so the case only matters for a running one.
- **A drop-in added and not yet loaded:** the check after `daemon-reload` catches it.
- **The live service on this machine:** its loaded WorkingDirectory is this checkout, so `./install.sh` keeps working without a flag (live proof).
- **The stand-in drifts from systemd:** each rule it mimics was probed on real systemd first (Result 3).

Tests first: T1

## Tasks

### T1 (main) Failing tests
- allow: `tests/test_install.py`
- check: `python3 -m py_compile tests/test_install.py`

### T2 (main) The fixes
- allow: `install.sh`
- forbid: `tests/test_install.py`
- check: `python3 -m unittest discover -s tests -q`
- check: `bash -n install.sh`

### T3 (main) README, evidence
- allow: `README.md` `evidence/**`
- forbid: `tests/test_install.py`
- check: `python3 -m unittest discover -s tests -q`

## Proof
1. The new tests fail on the merge base and pass on the branch. (O1, O2, O3, O4) (redgreen: tests/test_install.py; python3 -m unittest tests.test_install -q)
2. Verify and quality: unit tests and compileall pass, `bash -n install.sh`, `quality.py check --base main` has no finding; the new tests add at most 3 s. (O4)
3. Real systemd (throwaway units, removed after): the `show` answers the design relies on, and a path ending in a space is read without it. (O1, O2)
4. Live: `./install.sh` on this machine without a flag exits 0, the service runs the same folder, no error in the journal; a fresh clone's `install.sh` is refused with exit 1 and its messages. (Constraint) (evidence: evidence/2026-12-16-aim-17-install)
5. Mutations, each caught unless shown to be equivalent: the old file-reading check back; `!` not dropped; `~` not mapped; no `realpath` on the current folder; a missing folder counted as the same; NeedDaemonReload ignored; "cannot tell" treated as fresh; the check after writing dropped; the trailing-space rule dropped; `--move` ignored. (O1, O2, O3, O4)
6. README (read): install from any folder, `--move`, the refused names, the drop-in case. (O1, O2)
7. Ship: one commit to `0xdchu/agent-io-monitor-public` after the AIM-14 scan. (O5)

## Guardrails
1. (AIM-17) `install.sh` reads the installed unit file itself and misses drop-ins, escapes or symlinks -> `tests/test_install.py`
2. (AIM-17) a folder systemd reads differently (trailing space) is accepted -> `tests/test_install.py`

## Review log
- Review 1 (reviewer, Opus 5.5, head 103fe25): PASS, no BLOCKER or MAJOR.
  - Fixed after it, docs and comment only: MINOR 1 (the evidence named the private folder layout and the time zone; both masked, since this repo is copied to the public one); MINOR 2 (the stand-in's docstring now says it models a stopped or reloaded unit; real systemd answers NeedDaemonReload=yes for a running unit edited on disk, which install.sh refuses too).
  - Left for a new ticket: MINOR 3 (after a failed check after the reload, the new unit file stays written and loaded while a drop-in pins the old folder; README does not say so), MINOR 4 (the folder-name subtests share one home, so on the merge base only the first proves red on its own).

## Result
1. PASS: redgreen, red on the merge base (exit 1), green on the branch.
2. PASS: unit tests OK (whole suite 7.5 s), compileall, `bash -n install.sh`, `quality.py check --base main` no findings; `tests.test_install` (21 tests) takes 2.0 s.
3. PASS (real systemd 259 on this machine, throwaway units `aim17-*`, removed after): `systemctl --user show -p WorkingDirectory` gives the decoded folder for `WorkingDirectory = x` (spaces around `=`), `%%` and `%h`; a drop-in wins over the unit; the `-` prefix shows as `!x`; `~` shows as `~`; an unknown unit gives `LoadState=not-found` with exit 0; an inactive unit is re-read from disk at each `show`. A path ending in a space is shown without it, and the unit ran `pwd` in the folder without the space.
4. PASS (live): `./install.sh` on this machine, no flag: exit 0 in 0.42 s, unit holds this checkout, service active, `show` gives the same folder, no error in the journal, `once` exit 0. A fresh clone of the branch in a scratch folder ran its `install.sh`: exit 1, "already runs" this checkout, unit byte-for-byte unchanged, service not restarted. Messages and exit codes, paths masked: `evidence/2026-12-16-aim-17-install/`.
5. PASS: 14 mutations, all caught: the old file-reading check back, `!` not dropped, `~` not mapped, no `realpath` on the current folder, a missing folder counted as the same, NeedDaemonReload ignored, "cannot tell" treated as fresh (unit file present), another LoadState treated as fresh, an empty folder accepted, the check after writing dropped, its empty case dropped (survived first; a test was added), the trailing-space rule dropped, `--move` ignored, `%` not doubled.
6. PASS: README names install from any folder, systemd's view (drop-ins, symlinks), `--move`, the drop-in case and the refused names.
7. not run: ship step, after the merge (owner decision: one commit to the public copy).
