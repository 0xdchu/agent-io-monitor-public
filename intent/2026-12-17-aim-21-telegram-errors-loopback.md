---
status: shipped (PR #28) # draft → approved → planned → building → verified → shipped (PR #n)
---
# AIM-20 follow-up: chat id and raw text in Telegram errors, loopback spellings, untested branches
Plane AIM-21. GitHub issue #23. Filed from the reviews of AIM-20 (PR #22), owner rule: leftover MINORs go to a new ticket. Owner 2026-12-17: "implement". Thresholds, the agent list and the log format do not change.

## Problem
Seven small gaps remain after AIM-20:
- A Telegram error can carry the chat id into the monitor's log, which the repo's rules forbid.
- Telegram's error text is printed raw, so a newline or a terminal escape code in it reaches the screen.
- Some spellings of this machine's own address still send a local webhook through a configured proxy.
- Four branches have no test.
- `--setup` can lose its printed lines and still report success.
- In `doctor`, a backslash in a file name looks the same as an escape.
- `doctor` crashes when no home folder can be found.

## Outcome
1. **No chat id in a sender's error.** When Telegram's description of an error (on an HTTP error or on an answer without `"ok": true`) contains the configured chat id, the line the Telegram sender prints shows `<chat id>` in its place. Three forms are hidden: the id as written, the id without its minus sign, and, for an id starting with `-100` (a supergroup), the id without that prefix. Each form is hidden only when it has at least 5 digits. A channel's `@username` used as the chat id is hidden too, with or without the `@`, in any letter case. The token stays hidden as before.
2. **Error text stays one printable line.** In the description the Telegram sender prints, every character a terminal would not print as itself (control characters, line separators) is shown as a Python-style escape (`\n`, `\x1b`, `\u2028`), and so is a backslash (`\` → `\\`), so one error is one line and never moves the cursor or changes colours. Letters and emoji in any language are printed as they are.
3. **Every loopback spelling counts as this machine.** The webhook sender treats these hosts as this machine: `localhost` in any case with or without a trailing dot, any IPv4 address in `127.0.0.0/8`, written in full (`127.0.0.2`) or in the short or hex forms the C resolver also reads (`127.1`, `0x7f.0.0.1`), and `::1` in any spelling (`[0:0:0:0:0:0:0:1]`), including `::ffff:127.0.0.1`. As before, only this machine may be reached over plain `http://`; the list of its spellings grows. These hosts are always reached without a configured proxy. Every other host is treated as remote, exactly as before; so is an address with a trailing dot (`127.0.0.1.`), which the resolver sends to DNS as a name.
4. **The untested branches are tested.**
   - During `--setup`, a token check that Telegram answers with HTTP 200 but without `"ok": true` asks for the token again with the check-the-token advice.
   - The Telegram sender, run as a program with nothing of its own replaced, sends a message through an HTTPS proxy configured in the environment and exits 0; nothing leaves this machine.
   - Each of the three senders, run as a program with stdin closed, exits 1 with the one line `<sender> failed: <error class>` (the form AIM-20 set), and prints no traceback. With stdin read from a folder, Python itself stops before the sender runs (exit 1, its own fatal-error lines, no traceback); the test pins that exit code and that no traceback appears.
   - `+1` and a choice of more than six digits (`0000001`) are refused as a chat choice. ASCII digits naming one of the listed chats (1 to their count) are still accepted.
5. **Setup never reports success it could not print.** When `--setup` cannot write its own output (stdout on a full disk or closed), it exits 1 and its last stderr line is `cannot print the setup output (<error class>); the chat is stored in <path>: read it or run --setup again`. This happens only after the chat is stored. When a question cannot be shown or answered before that (stdout or stdin closed), setup stops with exit 1 and the line `cannot ask (<error class>): run aim-tg-send --setup again in a terminal`; the chat is not stored. Other earlier failures keep their own messages.
6. **Backslash shown unambiguously in `doctor`.** A backslash in any `doctor` detail is shown as `\\`, so a file name holding the two characters `\` `n` is shown as `\\n` and a name holding a newline as `\n`.
7. **`doctor` without a home folder.** With `HOME` unset and no password entry for the user, `python3 -m agent_io_monitor doctor` does not crash. It prints its rows and exits 1 (any FAIL row gives exit 1, as before). The state folder row is FAIL ("home folder unknown: set HOME or AIM_STATE") unless `AIM_STATE` is set. The config files row is WARN ("home folder unknown"). The sender row follows the usual order without the `cos-tg-send` step: `AIM_SEND` when set, else the desktop sender when `notify-send` is found, else FAIL. Importing the package never needs a home folder.

## Constraints
- Python 3 standard library only; no new dependency.
- The service, the senders and `doctor` write nothing new. Senders write only to stderr, except `--setup`, which writes to stdout and to its config file as before.
- A chat id redaction never changes whether a message counts as sent.

## Coverage
- Who: the owner and new users of the public copy; Telegram's Bot API; a webhook host on this machine; systemd (reads the service log).
- Trigger: an alert is due (service), or a user runs `test-alert`, `--setup` or `doctor`.
- Main path: unchanged; only error text, the local-host rule, the setup exit code and `doctor`'s rows when no home folder can be found change.
- Branches and failures:
  - Telegram refuses with a description that names the chat id, with or without its sign or `-100` prefix: the id is hidden.
  - A description holding a newline, an ESC sequence or a backslash is printed as one escaped line.
  - A local webhook spelled `127.1`, `127.0.0.2`, `LOCALHOST.`, `[0:0:0:0:0:0:0:1]` or `[::ffff:127.0.0.1]`: reached directly, over http or https. `127.example.com`, `localhost.example.com` and `10.0.0.1` stay remote.
  - A sender's stdin closed: exit 1, one line. Stdin a folder: Python stops at start, exit 1.
  - `--setup` stdout on `/dev/full` or closed: exit 1, last stderr line explains.
  - No `HOME` and no password entry: `doctor` rows, exit 1.
- Business rules: no token, webhook URL or chat id in any sender error line; one error is one line; plain http only to this machine; exit codes keep their meaning (0 sent, 1 not sent, 2 usage).
- Data and states: none new.
- Security and privacy: the chat id leaves the error text (a rule of this repo); a local webhook URL never goes to a proxy whatever its spelling. The only outside host is still `api.telegram.org` and the configured webhook.
- UI states: sender error lines on stderr, escaped and redacted; `--setup` failure line on stderr, exit 1; `doctor` rows as before, with `\\` for a backslash and the home-folder rows above.
- Limits: a short chat id (fewer than 5 digits) is left as is (it would hide unrelated numbers such as `HTTP 400`); `doctor` still within 10 s.

Flow: not needed: independent fixes, each one branch listed under Coverage and covered by unit tests.
Usability: not needed: a command-line tool and its messages, no screen.

## Out of scope
- `run`, `once`, `report` and `test-alert` without a home folder (they still stop with Python's error).
- The thread (topic) id in error text: it is not a secret and is often one or two digits.
- Escaping the webhook sender's own lines (it prints only an HTTP code or an error class).

## Open questions
None.
