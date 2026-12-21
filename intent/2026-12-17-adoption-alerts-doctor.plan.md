---
status: verified # draft → planned → building → verified
---
# Plan: easier to adopt (senders, default sender, `doctor`, alert hints)

Intent: `intent/2026-12-17-adoption-alerts-doctor.md` (approved 2026-12-17, owner's one-prompt assignment). Plane AIM-19, GitHub issue #20. Branch `aim-adoption-alerts-doctor`.

Verify runs in a Linux container (`python:3.12-slim`, uid 1000, through Colima on this Mac): the repo is Linux-only, and on macOS `tests.test_main` hangs and `tests.test_procfs` fails before this change. `$DOCKER_TEST` below stands for
`docker run --rm --user 1000:1000 -e HOME=/tmp -v "$PWD":/src:ro python:3.12-slim sh -c 'cp -r /src /tmp/w && cd /tmp/w && <command>'`.

## Files
1. `tests/test_notify.py`, `tests/test_hints.py`, `tests/test_senders.py`, `tests/test_main.py`: the new tests (T1).
2. `agent_io_monitor/hints.py` (new), `agent_io_monitor/notify.py`: hint lines, yearly line, sender choice (T2).
3. `senders/aim-desktop-send`, `senders/aim-tg-send`, `senders/aim-webhook-send` (new, executable) (T2).
4. `agent_io_monitor/__main__.py`: `doctor` (T3).
5. `README.md`, `evidence/2026-12-17-adoption/` (T4).

## Design
```
service ──alert──> notify.format_rate ──> hints.lines(agent, files, self, children, rate, tbw)
        └─text──> notify.send ──> resolve_sender(env, home, which) ──> <sender> -   (stdin = text)
                                                                       ├ senders/aim-desktop-send ─> notify-send
                                                                       ├ senders/aim-tg-send ─────> api.telegram.org
                                                                       └ senders/aim-webhook-send ─> WEBHOOK_URL host
CLI doctor ──> /proc, state folder, resolve_sender, systemctl --user is-active, procfs.snapshot
```
- **Stack:** stdlib Python 3. Senders are standalone executable scripts (shebang `#!/usr/bin/env python3`, no import of the package) so a user can copy one anywhere; each has `main(argv, ...)` with its transport passed in, and runs only under `if __name__ == "__main__"`, so tests load it by path with `importlib.machinery.SourceFileLoader`.
- **`notify.resolve_sender(env=None, home=None, which=shutil.which) -> (path | None, reason)`**: `AIM_SEND` non-empty → it; `<home>/.local/bin/cos-tg-send` is a file → it; `which("notify-send")` → `<repo>/senders/aim-desktop-send` (found from `notify.py`'s own path); else `(None, …)`. `send(text, sender=None)` with no sender returns `(False, "no sender: set AIM_SEND (README, Senders)")`. `sender_path()` and `DEFAULT_SENDER` go (no other user).
- **`hints.lines(agent, files, self_bytes, children_bytes, rate_bph, tbw) -> list[str]`**: known bugs, in table order, each once: Codex `(^|/)\.codex/logs_[^/]*\.sqlite(-wal|-shm)?$` (any agent); Antigravity basename `^task-[^/]*\.log$` when the agent is `agy` or `antigravity`. With none matched: children ≥ 80% of self+children → build line; self ≥ 80% → own-logs line. Then the yearly line: `rate_bph × 8760 / 1e12` TB per year, and when `tbw` > 0 the share `TB/year ÷ tbw`. `notify.format_rate(a, cwd, files, env=None)` reads `AIM_SSD_TBW` from `env` (default `os.environ`); a value that is not a positive number is ignored.
- **Senders:** read `KEY=value` files from `~/.config/agent-io-monitor/` (`telegram.env`: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `TELEGRAM_THREAD_ID`; `webhook.env`: `WEBHOOK_URL`, `WEBHOOK_FORMAT`). Usage `<sender> -` (exit 2 otherwise; `aim-tg-send --setup` too). Empty text → exit 1. Errors print the HTTP status and Telegram's `description`, or the exception class, never the token or URL.
  - desktop: `notify-send --app-name=agent-io-monitor --urgency=<critical, or normal for a text starting with ✅> -- agent-io-monitor <text ≤ 2000>`, 30 s timeout.
  - webhook: `slack` → JSON `{"text"}`, `discord` → JSON `{"content"}` (≤ 2000), `text` → `text/plain; charset=utf-8`; `https://` only, or `http://` to `localhost`, `127.0.0.1`, `::1`.
  - Telegram setup: token by `getpass`, checked with `getMe` (401 → ask again); stored with mode 0600 (written through `os.open(..., 0o600)`, the whole file rewritten, other keys kept); "send /start, then press Enter" → `getUpdates`, distinct (chat id, topic id) listed with type and title (a `message_thread_id` is a topic only when the message has `is_topic_message`; in a group without topics it is a reply chain, and no topic is stored); 409 → message, exit 1; none → retry on Enter; pick → stored; test `sendMessage`; prints the `systemctl --user edit agent-io-monitor` lines with this script's absolute path. EOF or Ctrl-C → exit 1.
- **`__main__.doctor(*, proc_root="/proc", env=None, home=None, which=shutil.which, run=subprocess.run, snapshot_fn=None) -> list[(level, check, detail)]`**, checks named `write counters`, `ASLR`, `state folder`, `sender`, `service`, `agents`. Counters: `<proc_root>/thread-self/io` has a `write_bytes` line. ASLR: `<proc_root>/sys/kernel/randomize_va_space`. Service: `run(["systemctl", "--user", "is-active", "agent-io-monitor"], timeout=5)`, OK only when it prints `active`. Agents: `snapshot_fn()` (default `procfs.snapshot(proc_root, agents())`), counted by agent name only. The sender is never run. `cmd_doctor` prints `f"{level:<4} {check}: {detail}"` per row and returns 1 when any row is FAIL. The state folder is `AIM_STATE` from `env`, else the default; the check creates it and writes and removes `.doctor-probe` in it.
- **Data:** no new file in the state folder (the probe is removed); the alert log format is unchanged.
- **Environment variables (names):** `AIM_SEND`, `AIM_SSD_TBW` (new), `AIM_STATE`, `AIM_AGENTS`.
- **Outside services:**

| Service | Auth | Fields | Limits |
|---|---|---|---|
| Telegram Bot API (`api.telegram.org`) | bot token in the URL path | `chat_id`, `text`, `message_thread_id`, `disable_web_page_preview` | 4096 chars a message (we cut at 4000); `getUpdates` keeps 24 h; 409 when a webhook or another poller reads the bot |
| Webhook host (user's) | secret URL | Slack `text`, Discord `content`, or the raw body | Discord 2000 chars |
| `notify-send` (local D-Bus) | the user's session bus | summary, body, urgency | needs a graphical session |

## Risks
- **The owner's machine stops sending to Telegram:** `cos-tg-send` stays first; a test pins it.
- **A secret in an error:** tests feed a refusal and an unreachable host and assert the token or URL is absent from stderr.
- **`notify-send` reads a body starting with `-` as an option:** `--` before the positional arguments; a test checks the argv.
- **A hint that is wrong:** only two known bugs, each matched by a precise path, each with a source; other hints are worded as "most likely".
- **`doctor` hangs on systemd:** 5 s timeout, `TimeoutExpired` → WARN; tested.
- **Desktop popups from a systemd user service:** need the session bus; not provable in a container (Proof 7, optional).

Tests first: T1

## Tasks

### T1 (main) Failing tests
- allow: `tests/test_notify.py` `tests/test_hints.py` `tests/test_senders.py` `tests/test_main.py`
- check: `python3 -m py_compile tests/test_notify.py tests/test_hints.py tests/test_senders.py tests/test_main.py`

### T2 (main) Hints, sender choice, bundled senders
- allow: `agent_io_monitor/hints.py` `agent_io_monitor/notify.py` `senders/**`
- forbid: `tests/test_notify.py` `tests/test_hints.py` `tests/test_senders.py` `tests/test_main.py`
- check: `python3 -m unittest tests.test_notify tests.test_hints tests.test_senders -q`
- check: `python3 -m compileall -q agent_io_monitor tests`

### T3 (builder) `doctor` command
- allow: `agent_io_monitor/__main__.py`
- forbid: `tests/test_notify.py` `tests/test_hints.py` `tests/test_senders.py` `tests/test_main.py`
- check: `docker run --rm --user 1000:1000 -e HOME=/tmp -v "$PWD":/src:ro python:3.12-slim sh -c 'cp -r /src /tmp/w && cd /tmp/w && python3 -m unittest tests.test_main -q'`
- check: `python3 -m compileall -q agent_io_monitor tests`

### T4 (main) README and evidence
- allow: `README.md` `evidence/**`
- forbid: `tests/test_notify.py` `tests/test_hints.py` `tests/test_senders.py` `tests/test_main.py`
- check: `python3 -m compileall -q agent_io_monitor tests`

## Review requirements
- T1 MEDIUM
- T2 HARD
- T3 MEDIUM
- T4 EASY

## Proof
1. The new tests fail on the merge base and pass on the branch, in the Linux container. (O1, O2, O3, O4, O5) (redgreen: tests/test_notify.py tests/test_hints.py tests/test_senders.py tests/test_main.py; docker run --rm --user 1000:1000 -e HOME=/tmp -v "$PWD":/src:ro python:3.12-slim sh -c 'cp -r /src /tmp/w && cd /tmp/w && python3 -m unittest tests.test_notify tests.test_hints tests.test_senders tests.test_main -q')
2. Whole suite and compileall pass in the Linux container (`$DOCKER_TEST` with `python3 -m unittest discover -s tests -q && python3 -m compileall -q agent_io_monitor tests`); `quality.py check --base main` has no finding.
3. `doctor` in the Linux container: with no sender it prints a FAIL row for `sender` and exits 1; with `AIM_SEND=/bin/true` it exits 0 with the service row WARN (no systemd there). (O4) (evidence: evidence/2026-12-17-adoption)
4. The webhook sender posts to a real local HTTP server in the container (`text` and `slack` formats), the server receives the text, the sender exits 0; with the server returning 500 it exits 1 and stderr names `HTTP 500` and not the URL. (O1) (evidence: evidence/2026-12-17-adoption)
5. A rendered rate alert for a Codex session writing `~/.codex/logs_2.sqlite-wal` at 3 GB/h with `AIM_SSD_TBW=600` shows the known-bug line and the yearly line (26.3 TB/year, 4.4%). (O5) (evidence: evidence/2026-12-17-adoption)
6. README (read): the Senders section (desktop, Telegram with `--setup`, webhook), the default order, `doctor` under Use, the new alert lines and `AIM_SSD_TBW`. (O6)
7. [optional] Live on the owner's Ubuntu machine: `doctor` exits 0, `AIM_SEND=<checkout>/senders/aim-desktop-send python3 -m agent_io_monitor test-alert` shows a popup, and the service restarted on the branch still sends through `cos-tg-send`. (O2)
8. [optional] Live Telegram setup with a real bot token (owner-only: needs a token). (O3)

## Review log
- Run 1, T1 review 1 (reviewer, d9a0fe7): FAIL, 2 MAJOR (look-alike localhost hosts untested; doctor-sends-nothing could not catch notify.send), 5 MINOR (fakes hid the URL in HTTPError, JSON-only webhook replies, no bot URL check, over-pinned encodings and wording, missing setup and doctor cases). Fixed in 30a285d.
- Run 1, T1 review 2 (fresh reviewer, 30a285d): FAIL, 2 MAJOR (a pre-existing 0644 telegram.env not checked for 0600 after setup; resolve_sender and send defaults never run), 4 MINOR. Run closed after two FAILs; owner chose to fix and open a new run (2026-12-17). Fixed in 7f8114c and 0384f26.
- Run 2, T1 review (fresh reviewer, 0384f26): PASS, 4 realistic MINOR, handled without changing the locked tests: doctor's default state folder and `capture_output=True, text=True` for systemctl went into the T3 brief (both in 90cf203); the token is never printed on a 401 and duplicate chats are merged across the whole list (both already so in T2).
- T3: the builder's run locked on the main tree's T4 changes (README, evidence: the main session's own, expected); the one-line `test-alert` help text in `agent_io_monitor/__main__.py` was then made by the main session.

- Run 2, T2 review 1 (hard-reviewer, b43f076): FAIL (FAIL 1 of T2). MAJOR: `http.client.InvalidURL` (a space or control character in the token or webhook URL, or a user:password in the URL) escaped the senders as a traceback quoting the secret, into stderr, the journal and alerts.jsonl. MINOR: the webhook followed a 301/302 as a GET and reported sent; `cos.is_file()` raising PermissionError would kill the service loop; the Codex hint's symlink-to-/tmp advice has no source (the issue's fixes are Codex updates); setup offline said "check the token" and an unreadable telegram.env gave a traceback.
- T3 review (reviewer, b43f076): PASS, 3 realistic MINOR: a bare `AIM_SEND` name on the PATH read as missing and a folder as OK; systemd's own reason (stderr) left out of the service row; `AIM_AGENTS` read from the process environment instead of `env`.
- Fixes for both, tests first: the locked tests gained regression cases, written by the main session acting as T1 (the sdlc rule: a locked test changes only through T1), each failing on b43f076; T2 and T3 then fixed. The three T3 fixes (a few lines in `doctor` and `agents`) were made by the main session, not a new builder run. Fresh reviews of T1, T2 and T3 follow.

## Guardrails
1. (run 1, T1 review 1) look-alike localhost hosts accepted for plain http -> `tests/test_senders.py`
2. (run 1, T1 review 1) doctor could run the sender through another path -> `tests/test_main.py`
3. (run 1, T1 review 2) setup leaves a hand-made 0644 telegram.env readable by others -> `tests/test_senders.py`
4. (run 1, T1 review 2) sender choice ignores AIM_SEND or HOME when called with defaults -> `tests/test_notify.py`
5. (run 2, T2 review 1) a token or webhook URL quoted by an error (InvalidURL, any exception, a traceback) -> `tests/test_senders.py`
6. (run 2, T2 review 1) a webhook 301/302 followed as a GET and reported sent -> `tests/test_senders.py`
7. (run 2, T2 review 1) an unsearchable ~/.local stops the service loop -> `tests/test_notify.py`

## Result

1. PASS: redgreen (`TMPDIR` under the home folder, so Colima's container sees the scratch copies): red on the merge base (exit 1), green on the branch (head 6de0cfc).
2. PASS: whole suite in the Linux container (python:3.12-slim, uid 1000): 389 tests OK (295 on main), compileall OK; `quality.py check --base main`: no findings. Mutations of the review fixes, each run against tests.test_senders, tests.test_notify and tests.test_main: 10 of 10 caught (narrow except in both senders, no token check in send and in setup, redirects followed, user:password allowed, unguarded `cos.is_file()`, no PATH lookup in doctor, systemd's reason dropped, `AIM_AGENTS` from the process environment).
3. PASS: `doctor` in the container with no sender: `FAIL sender: no AIM_SEND, no cos-tg-send, no notify-send: set AIM_SEND (README, Senders)`, `WARN service: systemd not reachable`, exit 1; with `AIM_SEND=/bin/true` and a process named `claude` running: all OK but the service WARN, `agents: claude ×1`, exit 0 in 0.14 s; `AIM_SEND=true` (a bare name) resolves to `/usr/bin/true`, OK. `evidence/2026-12-17-adoption/doctor.txt`.
4. PASS: real local HTTP server in the container: `text` and `slack` bodies received exactly as sent (`text/plain; charset=utf-8` and `application/json`, User-Agent `agent-io-monitor`), exit 0; server answering 500: exit 1, stderr `webhook refused: HTTP 500`, the URL's secret path absent. `evidence/2026-12-17-adoption/webhook-local-server.txt`.
5. PASS: rendered alert names openai/codex#28224 and `26.3 TB/year, 4.4% of the drive's 600 TBW endurance per year`; a second render (claude, 95% children, no TBW) shows the build line and `21.0 TB/year`. `evidence/2026-12-17-adoption/rendered-alerts.txt`.
6. PASS: README read: `## Senders` (the contract, the default order, `AIM_SEND`, the systemd override, desktop, Telegram with `--setup` and its error table, webhook with `WEBHOOK_FORMAT`), `## Use` (`doctor`, `test-alert`, `AIM_SSD_TBW`), `## Alerts` (the hint lines and the yearly share).
7. not run: needs the owner's Ubuntu desktop machine (this session runs on macOS; the container has no desktop session or systemd).
8. not run: owner-only, needs a real bot token.
