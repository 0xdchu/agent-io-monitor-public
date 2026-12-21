---
status: shipped (PR #30) # draft → approved → planned → building → verified → shipped (PR #n)
---
# AIM-21 follow-up: localhost. over DNS, getpass without a terminal, unpinned is_local guards, chat id hidden everywhere
Plane AIM-24. GitHub issue #27. Filed from the final reviews of AIM-21 (PR #28, all PASS). Owner 2026-12-17: "approved. implement", which also approves item 1's change to AIM-21 O3. Thresholds, the agent list and the log format do not change.

## Problem
AIM-21 counted `localhost.` (with a trailing dot) as this machine. The resolver sends that name to DNS, so a hijacking DNS could receive a secret webhook URL and the alert over plain http. In addition:
- the setup's token question stops with a bare error class when there is no terminal;
- three safety checks in the local-host rule have no test that would catch their removal;
- the ticket asked to hide a channel `@username` chat id only as a whole word, so that it would not garble words such as "supergroup"; the revised O4 keeps hiding it everywhere instead (privacy wins), so that garbling stays;
- one line in the AIM-21 plan quotes the wrong message.

## Outcome
1. **`localhost.` is remote.** The webhook sender treats `localhost` in any letter case, with no trailing dot, as this machine. `localhost.` in any letter case (`LOCALHOST.` too) is remote. A remote host is refused over plain http and keeps a configured proxy over https. Every other rule of AIM-21 O3 holds.
2. **The token question without a terminal.** When `--setup` cannot ask for the token, it stops with exit 1 and the last stderr line `cannot ask (<error class>): run aim-tg-send --setup again in a terminal`, where `<error class>` is the class name of the error raised by the token prompt, as in AIM-21 O5. This happens with no controlling terminal and stdin closed. No config file is created, an existing one is left unchanged, and the token is never shown. As before, the end of input at that question prints `stopped`, exit 1.
2b. **No blank line before `cannot ask` on the other questions.** The newline before `cannot ask` follows only the token prompt (written to stderr without a newline); the later questions prompt on stdout, so their `cannot ask` line has no blank line before it. Typed bytes that are not text at the token question are not called a terminal problem: they end in the program's one-line `aim-tg-send failed: UnicodeDecodeError`, as on `main`.
3. **Local-host guards pinned.** Tests fail if any of these three checks is removed:
   - an all-hex name (`cafe.de`, `dead.beef`) is remote;
   - a host with a space after an address (`127.0.0.1 evil.com`) is remote;
   - an address with a trailing dot (`127.0.0.1.`) is remote even where the C library would read it as an address. glibc refuses it already, so the test makes the C library accept every address.
4. **Chat id hidden wherever it appears (revised after the T2 hard review).** The ticket asked to hide a chat id only as a whole word, so that chat id `@group` leaves "supergroup" readable. The hard review showed that whole-word bounds let the id through where Telegram's text glues it to other characters: percent-encoded (`%40mychannel`, `%201234567890`), next to letters of other scripts (`找不到@mychannel`), or after an escape. On `main` all of these were hidden. Privacy wins: every form of AIM-21 O1, and both forms of a `@username` in any letter case, is hidden wherever it appears, even inside a longer word or number. "supergroup" may read "super<chat id>"; nothing leaks.
5. **AIM-21 plan wording.** The "O5, as built" bullet of `intent/2026-12-17-aim-21-telegram-errors-loopback.plan.md` quotes `cannot ask (<class>): …`, as the code and the AIM-21 intent do.

## Constraints
- Python 3 standard library only; no new dependency.
- No change to what the service, `doctor` or the senders write, beyond the lines named above.

## Coverage
- Who: the owner and new users of the public copy; Telegram's Bot API; a webhook host; DNS (must not get `localhost.`).
- Trigger: an alert is due, `test-alert`, or `--setup` run by hand, from cron or over `ssh -T`.
- Main path: unchanged.
- Branches and failures:
  - `http://localhost.:8080/hook`: refused (must start with https). With https, the proxy is kept.
  - `--setup` with no terminal and stdin closed: `cannot ask (…)`, exit 1, nothing stored.
  - `--setup` with no terminal and empty stdin: `stopped`, exit 1.
  - Chat id `@mychannel` in `chat_id=%40mychannel` or `找不到@mychannel的聊天`, and `1234567890` in `%3A%201234567890`: hidden.
- Business rules: plain http only to this machine; no token or chat id in any error line; exit codes keep their meaning.
- Data and states: none new.
- Security and privacy: a webhook URL never goes to DNS-chosen hosts over plain http, and never skips the proxy for one.
- UI states: the `cannot ask (…)` stderr line; the webhook refusal line as before.
- Limits: none new.

Flow: not needed: independent fixes, each one branch listed under Coverage and covered by unit tests.
Usability: not needed: a command-line tool and its messages, no screen.

## Out of scope
- `localhost` names under other top-level labels (`foo.localhost`): remote, as before.
- Thread (topic) ids in error text.

## Open questions
None.
