---
status: verified # draft → planned → building → verified
---
# Plan: AIM-24, the leftover review MINORs of AIM-21

Intent: `intent/2026-12-17-aim-24-review-minors.md` (owner 2026-12-17: "approved. implement"). Plane AIM-24, GitHub issue #27. Branch `aim-24-review-minors` from `main` (f7f7938).

## Files
1. `tests/test_senders.py`: the new tests (T1).
2. `senders/aim-webhook-send`, `senders/aim-tg-send` (T2).
3. `README.md`, `intent/2026-12-17-aim-21-telegram-errors-loopback.plan.md`, `evidence/2026-12-17-aim-24/` (T3).

## Design
Design: not needed: no new component, data or outside service.
- **O1:** in `is_local`, only `h == "localhost"` matches by name. Any host ending in `.` returns False before the address parse, `localhost.` included.
- **O2:** setup asks for the token through `secret(prompt)`, a wrapper like `ask()`. An `OSError`, `RuntimeError`, `AttributeError` or `ValueError` from `getpass_fn` becomes `NoOutput(<class>)`. `getpass`'s fallback with no terminal reads `sys.stdin`, which is `None` when stdin is closed, so it raises `AttributeError`; a closed stream raises `ValueError`. `EOFError` and `KeyboardInterrupt` pass through to `stopped`, as before.
- **O3:** tests call `is_local` directly:
  - `cafe.de` and `dead.beef` with the real `inet_aton`;
  - `127.0.0.1 evil.com`, which glibc's `inet_aton` reads as 127.0.0.1 if the regex gate is gone;
  - `127.0.0.1.` with `socket.inet_aton` patched to accept anything, so the trailing-dot check alone keeps it remote.
- **O4 (revised):** `clean()` replaces each form wherever it appears (`re.IGNORECASE`, as in AIM-21). The bounded version built first let encoded and glued ids leak (T2 hard review, issues 1 and 2).
- **O2b:** `secret()` re-raises `UnicodeError` before the other `ValueError`s. `NoOutput` carries `after_prompt`, so only the token prompt's `cannot ask` starts with a newline.
- **O5:** a one-line edit of the AIM-21 plan.
- **O2, as built (T1 review):** getpass's fallback writes its prompt to stderr with no newline, so the `cannot ask` line starts with a newline, as `stopped` does.

## Risks
- **A chat id no longer hidden** (O4): the AIM-21 O1 tests stay unchanged and must pass, covering every form on both paths.
- **A real local webhook refused** (O1): only `localhost.` changes; the AIM-21 local list minus `localhost.`/`LocalHost.` stays in the local tests.
- **Setup's normal Ctrl-C or EOF wording changed** (O2): the existing tests for `stopped` stay unchanged and must pass.

Tests first: T1

## Tasks

### T1 (main) Failing tests
- allow: `tests/test_senders.py`
- check: `python3 -m py_compile tests/test_senders.py`

### T2 (main) Senders
- allow: `senders/aim-webhook-send` `senders/aim-tg-send`
- forbid: `tests/test_senders.py`
- check: `python3 -m unittest tests.test_senders -q`
- check: `python3 -m compileall -q agent_io_monitor tests`

### T3 (main) README and the AIM-21 plan wording
- allow: `README.md` `intent/2026-12-17-aim-21-telegram-errors-loopback.plan.md` `evidence/**`
- forbid: `tests/test_senders.py`
- check: `python3 -m compileall -q agent_io_monitor tests`

## Review requirements
- T1 MEDIUM
- T2 HARD
- T3 EASY

## Proof
1. The new tests fail on the merge base and pass on the branch. (O1, O2, O3) (redgreen: tests/test_senders.py; python3 -m unittest tests.test_senders -q) The O4 tests (revised O4) pin leaks that `main` already hid, so they pass on the merge base too. (O4)
2. Whole suite and compileall pass; `quality.py check --base main` has no finding.
3. The AIM-21 plan's "O5, as built" bullet reads `cannot ask (<class>)` (read with grep). (O5)
4. README (read): Senders, Webhook paragraph no longer lists `localhost.` as local. (O1)
5. Live on this machine: `python3 -m agent_io_monitor doctor` shows every row OK.
6. The user-facing lines, run as programs in a new session (no controlling terminal): the webhook refusal for `http://localhost.:9/hook`, `cannot ask (…)` with stdin closed, `stopped` with an empty stdin, and no config file made. (O1, O2) (evidence: evidence/2026-12-17-aim-24)

## Review log
- T1 run 1 (reviewer): PASS with 1 MINOR, the newline after getpass's prompt. Fixed in T2 and recorded under "O2, as built".
- T1 run 2 (reviewer): PASS with 1 MINOR, `secret()`'s `OSError`/`RuntimeError`/`ValueError` branches untested. Fixed in T1 with `SetupTokenErrorsTest`.
- T2 run 1 (hard-reviewer): PASS with 4 MINORs, all fixed:
  1. and 2. Whole-word bounds let a chat id leak (other scripts, percent-encoded, after an escape). O4 is revised to hide the id everywhere; the T1 tests were changed to pin the leaks.
  3. `UnicodeDecodeError` was called a terminal problem. It is now re-raised.
  4. A blank line before `cannot ask` on the `ask()` path. The newline now applies only after the token prompt, and a test pins it.

## Result
1. PASS. `sdlc-check.py redgreen`: red on the merge base, green on the branch. Before the code: 98 tests, 10 failures, all in the new or moved tests; the guards passed and killed their mutants (T1 review).
2. PASS. Whole suite: 463 tests OK; compileall OK; `quality.py check --base main`: no findings.
3. PASS. `grep -c 'cannot ask (<class>)'` on the AIM-21 plan: 1.
4. PASS. README read, section Senders, under Webhook: "`localhost` (not `localhost.`, which goes to DNS)".
5. PASS. Live `doctor`: 7/7 OK, exit 0.
6. PASS. `evidence/2026-12-17-aim-24/messages.txt`: the refusal line, exit 1; `cannot ask (AttributeError): run aim-tg-send --setup again in a terminal`, exit 1; `stopped`, exit 1; only `webhook.env` in the config folder.
