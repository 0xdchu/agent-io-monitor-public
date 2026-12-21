---
status: shipped (PR #22)  # draft → approved → planned → building → verified → shipped (PR #n)
---
# AIM-19 follow-up: the eight review MINORs (senders, hints, doctor)
Plane AIM-20. GitHub issue #21. Filed from the final reviews of AIM-19 (PR #19, all PASS), owner rule: leftover MINORs go to a new ticket. Owner 2026-12-17: "implement". The parent intent is `2026-12-17-adoption-alerts-doctor.md`; thresholds, the agent list and the log format do not change.

## Problem
The AIM-19 senders, hints and `doctor` work, but eight small gaps remain: a printed service line systemd splits on a space, an alert that hides the build hint behind a known-bug hint, a Telegram answer counted as sent without checking it, untested safety nets, a setup prompt that crashes on a stray character, config files readable by others without a word, a hint that claims a fix without evidence, and two tests that can pass for the wrong reason.

## Outcome
1. **Service line.** `aim-tg-send --setup` prints the service line in systemd's quoted form, `Environment="AIM_SEND=<path>"`, with `%`, `\`, `"` and control characters in the path escaped so that systemd reads back the exact path, spaces included.
2. **Hints together.** When a known agent bug matches and one side (the processes the agent started, or the agent itself) wrote at least 80% of the window's bytes, the alert shows the known-bug line and that side's line. The hint lines after the file list (known bugs, the side line, the yearly line) stay at three at most, in that order: two known bugs leave room only for the yearly line.
3. **Telegram answers checked.** A Telegram answer that is not `"ok": true` (with HTTP 200) counts as not sent: exit 1 with Telegram's description when it gives one. A redirect is not followed and counts as not sent (the webhook sender already does so since AIM-19).
4. **No traceback, ever.** Each of the three senders (desktop, Telegram, webhook) run as a program turns any error its own code did not expect into exit 1 with one line naming the sender and the error class, never a traceback; proven with input that is not valid UTF-8. Its exit code means the same whatever happens to its output streams: with stdout or stderr closed, or stderr on a full disk, it still exits 0 when sent, 1 when not sent and 2 on wrong usage, writes nothing on stdout, and prints no traceback.
5. **Setup chat choice.** The chat prompt accepts only ASCII digits naming a listed chat; anything else (`²`, `١`, `1.0`) asks again.
6. **Readable config files.** The Telegram or webhook sender, when its config file has any permission bit for group or others, still sends and writes one warning line at each send naming the file and `chmod 600`. `doctor` gets a seventh check, `config files`: WARN naming each `*.env` file in `~/.config/agent-io-monitor/` with any permission bit for group or others, OK when none has one (also when the folder does not exist), WARN when the folder cannot be listed. Only regular files (or links to them) count. Every character a terminal would not print as itself (control characters, line separators, bytes that are not UTF-8) is shown escaped, so each check stays one line and `doctor` never stops on a file name.
7. **Codex hint with evidence.** The Codex hint names the version that holds all the fixes (0.145.0 or later: 0.143.0 holds the first, 0.145.0 the rest; the issue was closed in July 2026) instead of the vague "a fix exists"; the issue's state, the comments that name the fixed versions and the releases that hold the fixes are recorded under `evidence/`, and the URL of the Antigravity report the hint relies on is in the README.
8. **Tests that prove the path.** `doctor` reads `AIM_AGENTS` from the environment it is given when it lists processes itself (proven through `doctor` on a fake `/proc`, not through a helper); the webhook sender posts to `localhost`, `127.0.0.1` or `::1` directly even when a proxy is configured in the environment (proven with a bogus `http_proxy`), and the redirect test holds whatever proxy is configured.

## Constraints
- Python 3 standard library only; no new dependency.
- The service and `doctor` write nothing new; senders write only to stderr; setup writes only `~/.config/agent-io-monitor/`.
- A config-file warning never stops a send (a missed alert costs more than a warning).

## Coverage
- Who: a new user of the public copy; the owner; Telegram's Bot API; a webhook host; systemd (reads the printed line).
- Trigger: an alert is due (service), a user runs `doctor`, `test-alert` or `--setup`.
- Main path: unchanged from AIM-19, with the answers checked (O3), the warnings (O6) and the hint lines (O2).
- Branches and failures:
  - Telegram answers 200 with `"ok": false`, a body that is not JSON, or `null`: not sent, exit 1.
  - Telegram or a webhook answers 301, 302, 303, 307 or 308: not sent, exit 1, `HTTP 30x`.
  - A proxy is configured: remote webhooks and Telegram go through it as before; local webhooks do not.
  - A sender's stdin is not valid UTF-8, or any other error its code did not expect: exit 1, one line, no traceback.
  - `~/.config/agent-io-monitor/` missing, empty, or holding a 0644 file: `doctor` OK, OK, WARN.
  - A path with `%`, `\`, `"` or spaces in the printed service line.
- Business rules: a token or webhook URL never appears in any output (as in AIM-19); the new lines of an alert stay at three at most; a warning never blocks a send, even when stderr cannot be written.
- Data and states: no new file; `doctor` gets one more row.
- Security and privacy: the warning names the file, never its content; local webhooks skip the proxy, so a secret local URL never goes to a proxy.
- UI states: `doctor` rows as before plus `config files`, one line each; a sender warning on stderr starts with `warning:`; exit codes unchanged (0 sent, 1 not sent, 2 usage).
- Limits: at most 3 new alert lines; `doctor` still within 10 s.

Flow: not needed: independent fixes, each one branch listed under Coverage and covered by unit tests.
Usability: not needed: a command-line tool and notification text, no screen.

## Out of scope
- Configurable thresholds, English alert text, macOS support.
- Refusing to send with a readable config file.
- The proxy rule for Telegram (it is never local).

## Open questions
None.
