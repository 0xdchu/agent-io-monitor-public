---
status: verified # draft → planned → building → verified
---
# Plan: AIM-25, the leftover review MINORs of AIM-24

Intent: `intent/2026-12-21-aim-25-review-minors.md` (owner 2026-12-21: "Do aim-25"). Plane AIM-25, GitHub issue #32. Branch `aim-25-setup-prompt` from `main` (38a3198).

## Files
1. `tests/test_senders.py`: the new tests (T1).
2. `senders/aim-tg-send` (T2).
3. `intent/2026-12-17-aim-24-review-minors.md`, `intent/2026-12-17-aim-24-review-minors.plan.md`, `evidence/2026-12-21-aim-25/` (T3).

## Design
Design: not needed: no new component, data or outside service.
- **O1:** `ask()` in `setup` catches `OSError` apart from `RuntimeError`: it ends the prompt's line where `input()` wrote it (`input_prompt_to`: setup's stderr when the real `input()` reads and writes a terminal, else setup's stdout; a caller's input function writes stdout), flushed, then raises `NoOutput` as before. Builtin `input()` raises `RuntimeError` ("lost sys.stdin/stdout") before it writes the prompt, and an `OSError` either while writing the prompt (stdout full: `Watched` drops the newline too) or after it has written and flushed it (stdin unreadable). On EOF or Ctrl-C it does nothing, as on `main`: `stopped` keeps its leading newline (owner decision 2026-12-21; see Out of scope in the intent).
- **Where each prompt went (review rounds):** getpass prompts on the controlling terminal when it can open it, else on stderr; the real `input()` prompts on stderr when stdin and stdout are terminals (CPython's own line reader), where the terminal echoes the typed Enter, and on stdout otherwise; a caller's function prompts where it writes. Each way setup stops after a prompt, except Ctrl-D or Ctrl-C at a later question (as on `main`), ends that prompt's line there first, so the message that follows (`cannot ask`, `stopped`, the program's one line) starts a line and no stream gets a blank line.
- **O2:** `secret()` ends the token prompt's line where getpass wrote it before it re-raises a `UnicodeError`, an `EOFError` or `KeyboardInterrupt`, or raises `NoOutput`: the controlling terminal `TTY`, opened as getpass opens it (`O_RDWR | O_NOCTTY`, never created) and only when the prompt function is the real `getpass.getpass`; else setup's stderr (`Quiet`). `ask()` ends a later question's line on a `UnicodeError` unless `echo_ends` (the real `input()` on a terminal with stderr there too: the echoed Enter ended it). A program test like `SetupTokenWithoutTerminalTest` sets `PYTHONIOENCODING=utf-8:strict`: macOS has no `C.UTF-8` locale, so Python falls back to UTF-8 mode with `surrogateescape` and the bytes would only fail the token check (seen on this Mac).

## Risks
- **A blank line on stderr before `cannot ask`** (O1): `SetupRealInputTest` keeps its check, and the new test checks the combined stream.
- **A stray blank line on stdout when the prompt was never shown** (O1): an in-process test with `RuntimeError`.
- **The test passing by luck on another locale** (O2): strict decoding set in the test, run on macOS and in the Linux container.

Tests first: T1

## Tasks

### T1 (main) Failing tests
- allow: `tests/test_senders.py`
- check: `python3 -m py_compile tests/test_senders.py`

### T2 (main) The Telegram sender
- allow: `senders/aim-tg-send`
- forbid: `tests/test_senders.py`
- check: `python3 -m unittest tests.test_senders -q`
- check: `python3 -m compileall -q agent_io_monitor tests`

### T3 (main) AIM-24 records and evidence
- allow: `intent/2026-12-17-aim-24-review-minors.md` `intent/2026-12-17-aim-24-review-minors.plan.md` `evidence/**`
- forbid: `tests/test_senders.py`
- check: `python3 -m compileall -q agent_io_monitor tests`

## Review requirements
- T1 MEDIUM
- T2 HARD
- T3 EASY

## Proof
1. The new O1 and O2 tests fail on the merge base and pass on the branch. (O1, O2) (redgreen: tests/test_senders.py; python3 -m unittest tests.test_senders -q)
2. Mutants, each caught: no newline on stdout after `OSError`; the newline also after `RuntimeError`; no newline on stderr before the re-raise; the `UnicodeError` re-raise removed. (O1, O2)
3. Whole suite and compileall pass on macOS and in the Linux container (`python:3.12-slim`); `quality.py check --base origin/main` has no finding.
4. The AIM-24 intent title and Problem, and its plan's Proof 1 (read with grep). (O3)
5. The glued line, run as a program with stdin write-only and stderr into stdout, before and after. (O1) (evidence: evidence/2026-12-21-aim-25)

## Result
1. PASS. The branch's tests against `main`'s sender (38a3198), macOS 3.15, at 652bb99: 119 tests, 15 failures and 3 errors, all in four new classes (`SetupPromptLineTest`, `SetupUndecodableTokenAsProgramTest`, `TerminalInputLineTest`, `TokenPromptLineTest`); `StopAtLaterQuestionTest` and the end-of-input program test pin `main`'s own output, so they pass there by design (the tightened older ones pass there too); on the branch all pass. First run, before the review rounds: 104 tests, 4 failures in the Linux container.
2. PASS. Mutants, each caught by `tests.test_senders` (macOS 3.15), 27 in all across the rounds (listed in the review log); the last round's: `end_token_prompt()` twice on Ctrl-D or Ctrl-C (3 failing), twice before the token's `cannot ask` (6), `on_tty` without its stdin check (1). Ctrl-D and Ctrl-C at a later question were reverted to `main`'s behaviour after the second fix-check FAIL (owner); `StopAtLaterQuestionTest` pins it in all 8 layouts (mutants in the review log).
3. PASS. Linux container (`python:3.12-slim`, uid 1000, files streamed in with tar: Colima's bind mounts hung this session): 482 tests OK, compileall OK (at 652bb99, after the owner's revert; Colima's VM had stopped and was started again). macOS 3.15: `tests.test_senders` 119 OK (1 skipped); the system 3.9: only the 4 failures `main` has too (3 of `RunAsProgramTest`, the LibreSSL https proxy test; fixed on AIM-23's branch). The whole suite of `main` does not run on macOS (its Linux-only tests hang there; AIM-23 adds the skips). `quality.py check --base origin/main`: no findings.
4. PASS. `grep`: the AIM-24 title ends "chat id hidden everywhere"; its Problem says the revised O4 keeps the "supergroup" garbling; its plan's Proof 1 names (O1, O2, O3) under `redgreen` and O4 apart.
5. PASS. `evidence/2026-12-21-aim-25/messages.txt` (macOS, `/usr/bin/python3` 3.9.6): on `main` the glued `Press Enter once it is sent... cannot ask (OSError): …` and `Bot token from @BotFather (not shown): aim-tg-send failed: UnicodeDecodeError`; on the branch each on its own line, exit 1, no chat id stored.

## Guardrails
1. A failure line glued to the prompt it followed (`input()` failing after its prompt, an undecodable token, Ctrl-D or Ctrl-C at the token prompt) -> `tests/test_senders.py` (`SetupPromptLineTest`, `SetupUndecodableTokenAsProgramTest`, `TerminalInputLineTest`).
2. A newline sent where the prompt was not (a blank line on stderr or the terminal, a file created at `/dev/tty`, the terminal written for a caller's prompt function) -> `tests/test_senders.py` (`TokenPromptLineTest`, `test_a_later_question_on_a_terminal_gets_no_second_newline`, `test_an_input_function_given_by_the_caller_is_never_taken_for_the_terminal_input`).

## Review log
- T1, T2 run 1 (hard-reviewer): PASS with 4 `realistic` MINORs. Fixed tests first (2 new tests, failing before the fix; 1 tightened):
  1. Undecodable text at an `input()` question still glued the catch-all line to the prompt on stdout: `ask()` ends stdout's line on `UnicodeError`.
  2. With a controlling terminal, getpass prompts on it, so the stderr newline was a blank line when stderr went to a file: the newline goes to `/dev/tty` when it opens, else to stderr (pty test).
  3. The O2 test did not pin "a line of its own" (two newlines survived): it checks the last two lines and the end.
  4. O2's production change, found while writing the test, needs the owner's confirmation: asked before the merge.
  Mutants, each caught: two newlines on stderr, the newline always on stderr, none on the terminal, none in `ask()`. Linux container 469 OK; macOS 3.15 `tests.test_senders` OK; on the system 3.9 the 4 failures of `main` itself remain (fixed on AIM-23's branch).
- T1, T2 fix check (same hard-reviewer): **FAIL** (recorded, T1 and T2 1 of 2), 3 `realistic` MINORs on touched lines, all fixed tests first (each new test failing before):
  1. On a terminal the `ask()` newline doubled the echoed Enter (a blank line): skipped when the real `input()` reads and writes a terminal (CPython then prompts on stderr); a pty test with stderr on the terminal, and one with stdin on a terminal and stdout on a pipe (the newline is still needed there).
  2. `open("/dev/tty", "w")` could create a file where `/dev/tty` is missing: `os.open(O_RDWR | O_NOCTTY)`, as getpass.
  3. The newline went to the terminal even when a caller's prompt function never wrote there: only for the real `getpass.getpass`.
  Mutants, each caught: the newline always or never in `ask()`, the echo decided from stdin alone (first survived: the stdout-pipe test added), the terminal opened with create, the terminal for any prompt function or never, stderr also after the terminal. Linux container 474 OK; macOS 3.15 `tests.test_senders` OK; on the system 3.9 only `main`'s own 4 failures.
- T1, T2 run 2 (a new hard-reviewer, whole diff): PASS with 6 `realistic` MINORs, all fixed tests first (the new tests fail on 85c9b2c: 6 failures in 4 tests):
  1. `input()` on a terminal with stderr redirected prompts on stderr: the line is now ended where `input()` prompted (`input_prompt_to`), for an unreadable answer too; skipped only when the echoed Enter ended it (`echo_ends`: stderr on the terminal).
  2. The type-ahead pty helper raised `TypeError` in its reader thread: fixed, and every pty test reads the terminal all along.
  3. `input_fn is input` was unpinned: a caller's function on terminal stdin and stdout still gets its stdout line ended.
  4. No Guardrails, stale Result 3 counts: added, updated.
  5. O2's sender change: the owner accepted it under AIM-25 (2026-12-21), and approved push, PR and merge once every gate passes.
  6. Ctrl-D or Ctrl-C at the token prompt on a terminal with stderr redirected: the terminal's line ends there and stderr gets `stopped` with no blank line (the token prompt's `cannot ask` likewise; `NoOutput.after_prompt` is gone).
  Mutants, each caught: `input_fn is input` dropped, `echo_ends` ignored or without its stderr check, the terminal `input()` taken to prompt on stdout, `stopped` keeping its newline, no line end on Ctrl-D, none before the token's `cannot ask`. Linux 479 OK; macOS 3.15 116 OK.
- T1, T2 run 2 fix check (same hard-reviewer): **FAIL** (recorded, T1 and T2 2 of 2: the run closed, owner asked). MINORs 1 to 6 closed (1 for the case reported). Two new `realistic` MINORs on touched lines, no BLOCKER or MAJOR, no leak, exit codes unchanged:
  A. `echo_ends` assumes the echoed Enter ended the prompt line. With an undecodable answer at "Press Enter" the line is still glued, as on `main`, in three terminal cases: the answer typed before the prompt appears, terminal echo off (`stty -echo`), stderr on a second terminal. The typed-ahead case cannot be told apart in code: an owner decision to name them out of scope.
  B. The intent's O1 and Constraints still name only the stdout newline; the code also ends the line on stderr for `input()` on a terminal and changes `stopped` and the token's `cannot ask` there.
- Owner decision 2026-12-21 on the closed run: the three terminal cases of A are named in the intent's Out of scope; B fixed (O1, O2 and Constraints say where each line ends); one fresh hard-review of the whole diff, then push, PR and merge. The fresh review runs while AIM-23's run holds this session, so it carries no loop task line.
- Fresh hard-review (whole diff, no loop line): PASS with 4 `realistic` MINORs:
  1. An undecodable answer ended by Ctrl-D instead of Enter on a terminal stays glued, as on `main`. A fix from the decode error's bytes was tried and dropped: `input()` drops the line's last character before decoding, Enter or not. The owner named it out of scope (2026-12-21).
  2. Three mutants survived (a doubled line end on Ctrl-D/Ctrl-C and before the token's `cannot ask`; `on_tty` without its stdin check): the token-prompt tests now check the whole stderr or its last two lines and the terminal's end; an in-process test with stdin on a pipe and stdout and stderr on terminals.
  3. EOF at a later question with stdout and stderr apart: a blank line before `stopped`. `ask()` now ends the prompt's line on EOF and Ctrl-C (test: empty stdin, no terminal).
  4. Design O1 and O2, Results 1 and 2 out of date: rewritten.
- Fresh hard-review fix check (same hard-reviewer): **FAIL** (first in the owner-approved fresh sequence; a second FAIL stops for the owner). MINOR 1 recorded out of scope, 4 closed. Three issues:
  1. A regression from MINOR 3: stdin and stderr on a terminal, stdout redirected (`> file` or `| tee`), Ctrl-C or Ctrl-D at a later question showed `^Cstopped`. The prompt went to stdout, so the terminal line holds only the echoed `^C` and needs the newline before `stopped`. Fixed: `setup(stop_on_terminal=...)`, set by `main` when `input()` prompts on stdout and stdin and stderr are terminals; then `ask()` leaves the prompt's line alone and `stopped` keeps its leading newline. Test first: `StopAtLaterQuestionTest` (6 layouts of stdin, stdout and stderr, Ctrl-C and Ctrl-D each) was red on exactly this layout.
  2. Two surviving mutants (the handler ending stdout instead of the prompt's stream; KeyboardInterrupt dropped from it): both now caught by `StopAtLaterQuestionTest`.
  3. Result 3's counts were stale: updated.
  Mutants, each caught: the handler ending stdout; KeyboardInterrupt dropped; `stop_on_terminal` ignored, always on, without its stdin check, without its stderr check. Linux 482 OK; macOS 3.15 119 OK (1 skipped); 3.9 only `main`'s 4 failures; quality no findings; converge PASS.
- Fresh sequence fix check on f9a34a5 (same hard-reviewer): **FAIL** (second in the fresh sequence: stopped, owner asked). Issues 1 to 3 of the last check closed; no BLOCKER or MAJOR, no leak, exit codes unchanged. Three new `realistic` MINORs:
  1. Stdin on a pipe, stdout redirected (`> file` or `| tee`), stderr on the terminal: `stop_on_terminal` needs stdin on a terminal, so the line end goes to stdout and `stopped` lands on the terminal's open line (`Press Enter once it is sent... stopped`, `^Cstopped`). On `main` and at ed33f93 each was on its own line.
  2. `StopAtLaterQuestionTest` has no layout with stdin and stdout off the terminal and stderr on it; dropping `input_fn is input` from `stop_on_terminal` survives.
  3. Intent O2 and the plan's Design O1 still say Ctrl-D and Ctrl-C at later questions end the prompt's line; with `stop_on_terminal` the code keeps `\nstopped`.
- Owner decision 2026-12-21 on the second FAIL: Ctrl-C and Ctrl-D at a later question go back to `main`'s behaviour (the sender as at ed33f93), the blank line before `stopped` when stdout and stderr go apart named out of scope in the intent; the glued-prompt fix and the program test stay. Then one fix check by the same hard-reviewer, then push, PR and merge.
  Done: `senders/aim-tg-send` restored to ed33f93 (`stop_on_terminal` and the EOF and Ctrl-C handler in `ask()` gone); `StopAtLaterQuestionTest` now pins `main`'s output in all 8 layouts of stdin, stdout and stderr, Ctrl-C and Ctrl-D each (issue 2's missing layout included); the program test of EOF at "Press Enter" expects `main`'s `\nstopped`; intent O2, Constraints and Out of scope, plan Design O1 and Result 2 say so (issue 3). The two classes that patch `sys.stderr` collect garbage first: after the test rename an earlier test's unclosed HTTPError warned into it on every run. Mutants, each caught: the reverted line end on Ctrl-C/Ctrl-D at a later question (17 failing), `stopped` never with its newline (17), always with it (3). macOS 3.15: `tests.test_senders` 119 OK (1 skipped); 3.9: only `main`'s 4 failures; quality no findings; converge PASS.
- Fix check of 652bb99 (same hard-reviewer): **PASS**. Issues 1 to 3 closed; nine mutants caught; no BLOCKER or MAJOR. One `realistic` MINOR on an untouched line: Result 1 still said 118 tests, 16 failures and 3 errors against `main`'s sender; measured again (119, 15 and 3, in four classes) and corrected. Linux container at 652bb99: 482 OK, compileall OK (the check it had left owed).
- Owner decision 2026-12-21 (merge both): after AIM-23 merged (PR #36), rebased onto `main` 902e34a without conflicts. On the rebased head: macOS whole suite 552 OK on 3.15.2 (24 skipped) and on `/usr/bin/python3` 3.9.6 (25 skipped: `main`'s 4 failures were fixed by AIM-23), Linux container 552 OK (30 skipped), compileall clean, quality no findings, converge PASS.
