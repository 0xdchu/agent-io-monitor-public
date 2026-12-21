---
status: verified # draft → planned → building → verified
---
# Plan: AIM-21, the leftover review MINORs of AIM-20

Intent: `intent/2026-12-17-aim-21-telegram-errors-loopback.md` (owner 2026-12-17: "implement"). Plane AIM-21, GitHub issue #23. Branch `aim-21-telegram-errors-loopback` from `main` (3b1843a + #26).

Verify runs natively on the Ubuntu machine (Python 3.14). The no-home `doctor` proof runs in a `python:3.12-slim` container as a uid with no password entry.

## Files
1. `tests/test_senders.py`, `tests/test_main.py`, `tests/test_notify.py`: the new tests (T1).
2. `senders/aim-tg-send`, `senders/aim-webhook-send` (T2).
3. `agent_io_monitor/__main__.py`, `agent_io_monitor/store.py`, `agent_io_monitor/notify.py` (T3).
4. `README.md`, `evidence/2026-12-17-aim-21/` (T4).

## Design
Design: not needed: no new component, data or outside service; each fix stays inside the part AIM-19/20 made.
- **O1, O2:** `aim-tg-send` gets `clean(text, token, chat_id)`. It replaces the token as before. It then replaces each chat-id form of 5 or more digits with `<chat id>`, longest first: the id as written, the id without `-`, and the id without `-100`. Last, it escapes `\` as `\\` and every character for which `str.isprintable()` is false with its `repr` escape. `call()` passes `params.get("chat_id")` on both the HTTP-error path and the 200-without-ok path.
- **O3:** `aim-webhook-send` gets `is_local(host)`. A host is local when:
  - it is `localhost` after lower-casing and removing one trailing dot;
  - `ipaddress.ip_address` parses it as a loopback address, IPv4-mapped IPv6 included (checked through `.ipv4_mapped`);
  - it is made only of digits, dots and `x`/hex characters, and `socket.inet_aton` reads it into a `127.0.0.0/8` address (`127.1`).
  Both `url_allowed` and `opener_for` use `is_local` in place of `LOCAL_HOSTS`.
- **O4:** the code is unchanged; the new tests are guards.
  - The TLS test makes a throwaway CA and a server certificate for `api.telegram.org` with the `openssl` command (skipped when it is absent). It runs a local proxy that answers `CONNECT` by wrapping the socket in TLS and replying `{"ok": true}`, and runs the real sender with `https_proxy` set and `SSL_CERT_FILE` naming the CA.
  - The stdin cases run `<&-` and `< <folder>` for all three senders.
- **O5:** in `main`, `--setup` gets its stdout wrapped in a `Watched` stream, a `Quiet` that records a failed write or flush. After `setup` returns 0, main flushes the stream. If any write failed, main prints `cannot print the setup output (<ErrorClass>); the chat is stored in <path>: read it or run --setup again` on stderr and returns 1. `None` stdout counts as failed.
- **O5, as built:** the prompts also go through an `ask()` inside setup. An `OSError` or `RuntimeError` from `input()` (it cannot show its prompt on a full or closed stdout; `RuntimeError` is "lost sys.stdout") stops setup with `cannot ask (<class>): run aim-tg-send --setup again in a terminal` and exit 1. Before, it read as `cannot write telegram.env`. This happens before the chat is stored, so the message does not say it is stored.
- **O6:** `shown()` in `__main__.py` maps `\` to `\\` before the `repr` escapes.
- **O7:**
  - `store.py` replaces `DEFAULT_DIR` with a function, `default_dir()`, and `state_dir()` calls it.
  - `notify.resolve_sender` treats a `RuntimeError` or `KeyError` from `Path.home()` as no `cos-tg-send`.
  - `doctor` finds its home once (its `home` argument, else `Path.home()`, `None` when unknown) and builds the state folder row and the config files row from it, as the intent says. The state folder now follows the `home` argument too; before, it always took the real home. With `home=None`, as the CLI calls it, the path is the same as `state_dir()`.

## Risks
- **A real alert lost to a wrong local-host rule** (O3): remote hosts that look local (`127.example.com`, `localhost.example.com`, `10.0.0.1`, `::2`) are tested to keep the proxy and to be refused over http.
- **Redaction that hides the wrong text** (O1): a 4-digit chat id is tested to stay as is, and `HTTP 400` is never touched.
- **A setup that now fails on a working terminal** (O5): the happy-path setup test still exits 0 with a normal stdout.
- **The real service losing its state folder** (O7): `state_dir()` with `HOME` set gives the same path as before (tested), and the live `doctor` on this machine still shows the same folder.

Tests first: T1

## Tasks

### T1 (main) Failing tests
- allow: `tests/test_senders.py` `tests/test_main.py` `tests/test_notify.py`
- check: `python3 -m py_compile tests/test_senders.py tests/test_main.py tests/test_notify.py`

### T2 (main) Senders: chat id, escapes, loopback, setup output
- allow: `senders/aim-tg-send` `senders/aim-webhook-send`
- forbid: `tests/test_senders.py` `tests/test_main.py` `tests/test_notify.py`
- check: `python3 -m unittest tests.test_senders -q`
- check: `python3 -m compileall -q agent_io_monitor tests`

### T3 (main) `doctor` backslash and no home folder
- allow: `agent_io_monitor/__main__.py` `agent_io_monitor/store.py` `agent_io_monitor/notify.py`
- forbid: `tests/test_senders.py` `tests/test_main.py` `tests/test_notify.py`
- check: `python3 -m unittest tests.test_main tests.test_notify tests.test_store tests.test_service -q`
- check: `python3 -m compileall -q agent_io_monitor tests`

### T4 (main) README and evidence
- allow: `README.md` `evidence/**`
- forbid: `tests/test_senders.py` `tests/test_main.py` `tests/test_notify.py`
- check: `python3 -m compileall -q agent_io_monitor tests`

## Review requirements
- T1 MEDIUM
- T2 HARD
- T3 HARD
- T4 EASY

## Proof
1. The new tests fail on the merge base and pass on the branch. (O1, O2, O3, O4, O5, O6, O7) (redgreen: tests/test_senders.py tests/test_main.py tests/test_notify.py; python3 -m unittest tests.test_senders tests.test_main tests.test_notify -q)
2. Whole suite and compileall pass; `quality.py check --base main` has no finding.
3. In a `python:3.12-slim` container, as uid 4242 (no password entry) with `HOME` unset, `python3 -m agent_io_monitor doctor` prints its rows, the state folder row FAIL with "home folder unknown", and exits 1 with no traceback. (O7) (evidence: evidence/2026-12-17-aim-21)
4. Live on this machine: `python3 -m agent_io_monitor doctor` shows every row OK with the same state folder as before, and `once --seconds 10` prints the table, exit 0. (O6, O7)
5. README (read): Senders, the webhook paragraph names the local-host rule of O3, and the Telegram errors note says the chat id is hidden. (O1, O3)

## Review log
- T1 run 1 (reviewer): PASS with 4 MINORs. Three were fixed as T1 in 31b534f: https to a local host, the 5-digit edge, and single-number and octal loopback forms. The fourth (O4 narrowed for stdin from a folder, which Python itself refuses) goes to the owner in the summary.
- T1 run 2 (reviewer), T2 and T3 (hard-reviewer): PASS with MINORs, all fixed in one commit:
  - `<chat id>` must take the id's place (test).
  - The real `input()` path of setup is tested: stdout closed and stdin closed stop with `cannot ask (…)`. The message no longer blames stdout for a closed stdin.
  - `cli.shown` is no longer called directly.
  - An address with a trailing dot (`127.0.0.1.`) is remote: the resolver asks DNS for it.
  - A channel `@username` chat id is hidden in any case.
  - `doctor` takes the default state folder from `store.default_dir(home)`, not from a copy.
  The intent's O1, O3 and O5 say so.

## Result
1. PASS. `sdlc-check.py redgreen`: red on the merge base (exit 1), green on the branch. Before the code: 154 tests, 39 failures and 4 errors, all in the new tests; the guards passed.
2. PASS. Whole suite: 454 tests OK; compileall OK; `quality.py check --base main`: no findings.
3. PASS. `evidence/2026-12-17-aim-21/doctor-without-home.txt`. On `main`: a traceback from `store.py`, exit 1. On the branch: 7 rows (state folder FAIL "home folder unknown: set HOME or AIM_STATE", config files WARN "home folder unknown"), exit 1, no traceback.
4. PASS. Live `doctor`: 7/7 OK, state folder `~/.local/state/agent-io-monitor` as before, exit 0. `once --seconds 10`: table printed, exit 0.
5. PASS. README read, section Senders. Under Telegram, the paragraph after the common errors table: token and chat id replaced, control characters escaped, the setup output failure. Under Webhook: the local-host spellings, http only to them, never through a proxy.
