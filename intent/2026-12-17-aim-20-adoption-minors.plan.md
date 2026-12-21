---
status: verified # draft → planned → building → verified
---
# Plan: AIM-20, the eight review MINORs of AIM-19

Intent: `intent/2026-12-17-aim-20-adoption-minors.md` (approved 2026-12-17, owner: "implement"). Plane AIM-20, GitHub issue #21. Branch `aim-20-adoption-minors`, stacked on `aim-adoption-alerts-doctor` (PR #19, not merged yet); the PR targets that branch.

Verify runs in a Linux container as in AIM-19 (`python:3.12-slim`, uid 1000, through Colima): on macOS `tests.test_main` hangs (pre-existing).

## Files
1. `tests/test_senders.py`, `tests/test_hints.py`, `tests/test_main.py`, `tests/helpers.py`: the new tests (T1).
2. `senders/aim-tg-send`, `senders/aim-webhook-send`, `senders/aim-desktop-send`, `agent_io_monitor/hints.py` (T2).
3. `agent_io_monitor/__main__.py`: `config files` check (T3).
4. `README.md`, `evidence/2026-12-17-aim-20/` (T4).

## Design
Design: not needed: no new component, data or outside service; each fix stays inside the part AIM-19 made:
- **O1:** `service_line(path)` in `aim-tg-send`: `Environment="AIM_SEND=` + path with `\` → `\\`, `"` → `\"`, `%` → `%%`, newline → `\n`, tab → `\t`, any other control character → `\xNN` + `"`. The test reads it back with a strict reader of systemd's quoting (double quotes, only those escapes, `%%` → `%`); the evidence reads it back with systemd 255 itself.
- **O2:** `hints.lines`: known bugs, then the share line when one side wrote ≥ 80% and fewer than two known bugs matched, then the yearly line.
- **O3:** `call()` in `aim-tg-send`: a 200 body that is not a dict with `ok` true raises `TgError` with `description` when present (`telegram refused: <description>`, or `telegram answered without ok`); the Bot API calls go through an opener with the same `NoRedirect` handler as the webhook sender.
- **O4:** unchanged code (the AIM-19 `__main__` catch-all); new tests run each sender as a program with stdin bytes `b"\xff\xfe"` under `LANG=C.UTF-8`.
- **O5:** the choice must match `[0-9]{1,6}` (ASCII; `int()` refuses 4301+ digits), then be in range.
- **O6:** `warn_if_open(path, stderr)` in each sender, right after the config is read (before any key check): `stat()` (follows a link) `.st_mode & 0o077` prints `warning: <path> is open to group or others: chmod 600 <path>`, guarded so a failed write never stops the send; `main` turns a closed stderr (`None`) into a sink, and run as a program a stderr that cannot be flushed at exit leaves the exit code as is (`os._exit`). `doctor`'s 7th row, `config files`, lists with `os.scandir` (an unlistable folder is a WARN) the regular `*.env` files, or links to them, under `<home>/.config/agent-io-monitor/` with mode `& 0o077`, control characters in names escaped; the check order is `write counters`, `ASLR`, `state folder`, `sender`, `config files`, `service`, `agents`.
- **O7:** the Codex line: "… (openai/codex#28224, closed 07/2026). Update Codex to 0.145.0 or later; until then, quit Codex when you are not using it." (English since AIM-22) The Antigravity report's URL goes into the `hints.py` comment and the README. `evidence/2026-12-17-aim-20/codex-28224.txt` holds `gh issue view` state and closed date and the comment lines naming 0.143.0 and 0.145.0.
- **O8:** the webhook sender builds its opener per call, `opener_for(url)`: for a local host `build_opener(urllib.request.ProxyHandler({}), NoRedirect)` (no proxy), otherwise `build_opener(NoRedirect)`. The `doctor` test writes a fake `/proc` with `tests.test_procfs.make_proc` and passes `env={"AIM_AGENTS": "foo", ...}` with no `snapshot_fn`.

- **Run 2 (owner 2026-12-17: "A", after run 1 closed on T1's second FAIL):** each sender's `main` wraps its stderr in a small `Quiet` stream (a write or flush that raises `OSError`/`ValueError` is dropped; `None` becomes a sink), so a usage or warning line on a full or closed stderr never changes the exit code; `run_as_program()` (all three senders) calls `main`, turns an unexpected error into exit 1 with one line, then flushes stdout and stderr when they exist and leaves with `os._exit(rc)` when a flush fails, so the interpreter's own exit flush cannot turn the code into 120. `doctor`'s `shown()` escapes each character for which `str.isprintable()` is false (surrogates from non-UTF-8 names included) with its `repr` escape, and every path in its rows goes through it.

## Guardrails
1. Config permission checks tested with a few modes only (confirmed twice: `doctor` with read bits, then the webhook sender) -> `tests/helpers.py` `EACH_GROUP_OTHER_BIT`, used by the Telegram, webhook and `doctor` tests: every single group/other bit, one mode each.
2. Senders checked for closed or full streams only through `main` (a regression slipped through) -> `tests/test_senders.py` `StreamsAsProgramTest`: all three senders run as programs with stdout closed, stderr closed, both closed and stderr on `/dev/full`, for sent, not sent and usage.

## Risks
- **An alert reported sent but lost** (O3): the "ok" check is tested with `{"ok": false}`, `{}`, `[]`, `null` and a non-JSON body.
- **A warning that blocks sending** (O6): tests assert exit 0 and the request made with a 0644 file.
- **Proxy users lose remote webhooks** (O8): the remote path keeps the default `ProxyHandler`; a test checks a remote URL still asks the injected opener (no change to the injected `urlopen`).
- **Wrong systemd quoting** (O1): unit-tested against the documented rules; a real systemd read-back is an optional proof on the Ubuntu machine.

Tests first: T1

## Tasks

### T1 (main) Failing tests
- allow: `tests/test_senders.py` `tests/test_hints.py` `tests/test_main.py` `tests/helpers.py`
- check: `python3 -m py_compile tests/test_senders.py tests/test_hints.py tests/test_main.py tests/helpers.py`

### T2 (main) Senders and hints
- allow: `senders/**` `agent_io_monitor/hints.py`
- forbid: `tests/test_senders.py` `tests/test_hints.py` `tests/test_main.py` `tests/helpers.py`
- check: `python3 -m unittest tests.test_senders tests.test_hints -q`
- check: `python3 -m compileall -q agent_io_monitor tests`

### T3 (main) `doctor` config files check
- allow: `agent_io_monitor/__main__.py`
- forbid: `tests/test_senders.py` `tests/test_hints.py` `tests/test_main.py` `tests/helpers.py`
- check: `docker run --rm --user 1000:1000 -e HOME=/tmp -v "$PWD":/src:ro python:3.12-slim sh -c 'cp -r /src /tmp/w && cd /tmp/w && python3 -m unittest tests.test_main -q'`
- check: `python3 -m compileall -q agent_io_monitor tests`

### T4 (main) README and evidence
- allow: `README.md` `evidence/**`
- forbid: `tests/test_senders.py` `tests/test_hints.py` `tests/test_main.py` `tests/helpers.py`
- check: `python3 -m compileall -q agent_io_monitor tests`

## Review requirements
- T1 MEDIUM
- T2 HARD
- T3 MEDIUM
- T4 EASY

## Proof
1. The new tests fail on the merge base and pass on the branch, in the Linux container. (O1, O2, O3, O4, O5, O6, O8) (redgreen: tests/test_senders.py tests/test_hints.py tests/test_main.py; docker run --rm --user 1000:1000 -e HOME=/tmp -v "$PWD":/src:ro python:3.12-slim sh -c 'cp -r /src /tmp/w && cd /tmp/w && python3 -m unittest tests.test_senders tests.test_hints tests.test_main -q')
2. Whole suite and compileall pass in the Linux container; `quality.py check --base aim-adoption-alerts-doctor` has no finding; mutations of each fix are caught.
3. The Codex evidence file holds the issue's state (closed, July 2026), the comment lines that name the fixed versions and the releases that hold each fix; the hint names 0.145.0. (O7) (evidence: evidence/2026-12-17-aim-20)
4. `doctor` in the container with a 0644 `telegram.env` under the home folder shows `WARN config files` naming it; after `chmod 600` it shows OK. (O6) (evidence: evidence/2026-12-17-aim-20)
5. README (read): the config-file warning and `doctor`'s new row, the Codex fixed version, the Antigravity source. (O6, O7)
6. [optional] On the Ubuntu machine: a drop-in with the printed service line for a checkout path holding a space, read back with `systemctl --user show -p Environment`, gives the exact path. (O1)

## Review log
- T1 run 1: reviewer PASS with 7 MINORs; 1-6 fixed as T1 in 821984b (every redirect code 301/302/303/307/308 for both senders; any group or other bit, 0640/0620/0604/0610; two open files both named by `doctor`; the systemd reader refuses escapes other than `\\` and `\"`; the Telegram opener keeps a configured proxy; the default-opener test fails fast instead of reaching Telegram when the opener is bound too early). 7 was a report accuracy note: `test_doctor_lists_processes_with_the_agent_names_of_the_given_environment` also passes on the old code, as a guard (the AIM-19 code already honoured `AIM_AGENTS`; O8 only adds the test through `doctor`).

- Run 1 round 2: T1 reviewer PASS, T2 hard-reviewer PASS, T3 reviewer PASS, with 12 MINORs in all, each fixed tests first (T1 commit, then T2, T3, T4):
  - T1: a test that could reach the real Telegram API on old code now fails fast behind a bogus proxy; every local host spelling (`localhost`, `LOCALHOST`, `[::1]`); a 30x reaching `send` exits 1 with `HTTP 30x`; the webhook warning is one line.
  - T2: a warning never blocks a send when stderr cannot be written (a full disk); control characters in the service line are escaped (`\n`, `\t`, `\xNN`, as systemd's C unescaping reads them); the Telegram warning comes before the missing-key check; a chat answer longer than six digits is asked again (`int()` refuses 4301+ digits); the Codex hint names 0.145.0, the first release with all five fixes (the evidence file now records which release holds each fix).
  - T3: a folder that cannot be listed warns (`Path.glob` hid `PermissionError`); a dangling `*.env` link is skipped instead of hiding the other files; a folder named `*.env` is not counted.
  - The intent's O1, O6, O7 and a business rule say so (same commit as the tests).

- Run 1 round 3: T2 hard-reviewer PASS, T3 reviewer PASS, T1 reviewer **FAIL** (recorded, 1 of 2): two MAJORs, the `doctor` test used only read bits (a `& 0o044` mask passed every test) and never a link to a real file (`stat(follow_symlinks=False)` passed). Fixed tests first, with the MINORs of all three reviews:
  - T1: `doctor` tested with 0620/0610/0602/0601 and with links to a 0600 and a 0644 file; both senders with a linked config; setup whose test message Telegram refuses (`"ok": false`) is not reported sent; a closed stderr; each sender run as a program with stderr on `/dev/full`; a file name with a newline; the `doctor` help. Each reviewer mutation is now in `mutate20.py` and caught.
  - T2: run as a program, a stderr that cannot be written no longer turns the exit code into 120 (the warning guard only held for an injected stream); a closed stderr no longer moves output to stdout; the plan's Design matches the code (O1, O5, O6, O7, Proof 3).
  - T3: the `doctor` help names `config files`; control characters in file names are escaped; the unlistable-folder check is skipped as root (root lists any folder).
  - Left as is: the default-opener test patches the module's `OPENER` (accepted by the reviewer: Telegram's URL is fixed, and the test fails fast behind a bogus proxy).

- Run 1 closed: T1 failed review a second time (MAJOR: the webhook warning was tested only with read or write bits, a `& 0o066` mask survived; MINORs: remote proxy only through `opener_for`, the answer "0" could not fail, webhook warn-before-key-check not pinned). The T2 hard review of the same round failed as well, after the run had closed (MAJOR: the round-3 exit flush called `sys.stdout.flush()` unguarded, so with stdout closed a sent alert exited 1 with a traceback; MINORs: no as-program test with closed streams, usage on a full stderr exited 1, the desktop sender lacked the stream fixes). The T3 review passed with a MINOR (names that are not UTF-8, C1 controls, line separators and the folder path were not escaped).
- Run 2 (owner: "A"): both guardrails above; every finding of run 1 has a test that failed on 3eb143e (`~/.cache/aim-verify/aim20-red4.log`, 18 failures, 1 error); fixed with `Quiet` and one `run_as_program` in all three senders, and `shown()` over every `doctor` row. Two mutants of the runner were equivalent (the runner passed `Quiet` to a `main` that wraps it again): the runner now leaves the wrapping to `main`, and the desktop sender's `main` got its own closed/full stderr test. The redundant guard inside `warn_if_open` is gone: `Quiet` is the one guard. Every mutant the reviewers found surviving is now in `mutate20.py`.

- Run 2 round 1: T2 hard-reviewer PASS, T3 reviewer PASS, T1 reviewer **FAIL** (1 of 2): MAJOR, guardrail 2 left out the unexpected error, so a catch-all printing to the raw `sys.stderr` (None when closed: the line goes to stdout) passed every test. Fixed tests first, with the MINORs of all three reviews:
  - T1: guardrail 2 adds the outcome "unexpected error" (stdin not UTF-8, strict decoding) for every sender and stream set-up, and checks the one line; every `doctor` row gets odd characters (state folder and sender paths too) and more kinds of them (U+202E, U+200B, U+2029, DEL, tab, ESC); the program matrix runs behind `BOGUS_PROXY` and the remote proxy test uses `.invalid`, so no mutant can reach a real host; a stream closed inside the process (`ValueError`) for each sender; DEL in the service line; every local host spelling through `main`. Each surviving mutant the reviewers named is now in `mutate20.py`.
  - T2: Telegram's `description` (on both the HTTP error and the 200 path) has the token, and its secret part alone, taken out before it is printed: a proxy that quotes the bot URL can no longer put the token in the monitor's log; the unused `import io` lines are gone.
  - T3: blank lines.
  - Left, by decision: `--setup` with stdout on a full disk loses its printed lines while exiting 0 (setup is interactive; the send path writes nothing on stdout); a backslash in a file name reads the same as an escape (the intent asks for one line per check, not for unambiguous names).

## Result
1. PASS, redgreen: red on the merge base `aim-adoption-alerts-doctor` (exit 1), green on the branch, in the Linux container.
2. PASS, whole suite 429 tests OK and compileall OK (python:3.12-slim, uid 1000; main 295, PR #19 389); `quality.py check --base aim-adoption-alerts-doctor`: no findings; 59 of 59 mutations caught (each fix, and every mutant a reviewer found surviving; one, the secret-only redaction, survived until its test was added and was rerun), log `~/.cache/aim-verify/aim20-mutate.log`.
3. PASS, `evidence/2026-12-17-aim-20/codex-28224.txt`: state CLOSED, closed 2026-07-12T16:35:34Z, the comments "0.143.0 (published today) actually has #29599 in it now, and it works" and "0.144.1 does not have #31789, #31790, #31791, and #31792", and the release check: 0.143.0 holds #29599, 0.145.0 (published 2026-07-21) holds all four others; the hint reads "Update Codex to 0.145.0 or later" (English since AIM-22).
4. PASS, `evidence/2026-12-17-aim-20/doctor-config-files.txt` (from the round 1 code; the round 2 change keeps these two rows, `test_config_files_*` cover the rest): a 0644 `telegram.env` gives `WARN config files: open to group or others (secrets): …/telegram.env: chmod 600 each`, exit 0; after `chmod 600`, `OK config files`.
5. PASS, README read: `## Senders` (the config-file warning; the quoted `Environment=` line; an answer without `"ok": true` or a redirect is not sent), `## Alerts` (the side line also beside a known bug, at most three; Codex 0.145.0 or later; the Antigravity report link), `doctor` under Use (the config files check).
6. not run: needs `systemctl --user` on the Ubuntu machine. In its place: systemd 255.4 (ubuntu:24.04, `systemd --test`) stored 9 of 9 printed lines exactly, paths with a space, `%`, `%h`, quotes, backslashes, a trailing backslash, newline, tab, CR, other control characters, `$HOME` and non-ASCII (`evidence/2026-12-17-aim-20/systemd-readback.txt`).
