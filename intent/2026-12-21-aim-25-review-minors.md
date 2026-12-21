---
status: shipped (PR #35) # draft → approved → planned → building → verified → shipped (PR #n)
---
# AIM-24 follow-up: a glued setup prompt, the undecodable token line pinned, AIM-24 intent wording
Plane AIM-25. GitHub issue #32. Filed from the final reviews of AIM-24 (PR #30, all PASS), under the owner's rule that leftover MINORs go to a new ticket. Owner 2026-12-21: "Do aim-25". Thresholds, the agent list and the log format do not change.

## Problem
- When `input()` fails after it has written its prompt (stdin unreadable) and stdout and stderr go to the same place, setup prints one glued line: `Press Enter once it is sent... cannot ask (OSError): …`.
- Typed bytes that are not text at the token question end in `aim-tg-send failed: UnicodeDecodeError` (AIM-24 O2b), but only `main()` raising is tested; no test runs the program.
- The AIM-24 intent's title and Problem still list the "supergroup" garbling as something to fix, though its revised O4 drops it; its plan's Proof 1 names O4 under `redgreen`, but the O4 tests pass on `main`.

## Outcome
1. **The prompt line ends before `cannot ask`.** When `input()` fails with `OSError`, setup ends the prompt's line where `input()` wrote it (a newline, flushed) before it writes `cannot ask (OSError): run aim-tg-send --setup again in a terminal` to stderr: on stdout, or on stderr when stdin and stdout are terminals (CPython's `input()` prompts on stderr there). With the streams in one place, `cannot ask` starts its own line; no stream gets a blank line (AIM-24 O2b). When `input()` fails before its prompt (`RuntimeError`, "lost sys.stdin"), nothing is added.
2. **The undecodable token line pinned as a program, on a line of its own.** A test runs `aim-tg-send --setup` with the real `getpass`, no controlling terminal, and stdin `\xff\xfe` decoded strictly: exit 1, the last stderr line `aim-tg-send failed: UnicodeDecodeError`, no traceback, no config file. Found while writing it (2026-12-21): getpass leaves its prompt on stderr with no newline, so the line read `Bot token from @BotFather (not shown): aim-tg-send failed: UnicodeDecodeError`. Setup now ends that line first where getpass wrote it (the controlling terminal when there is one, else stderr), so stderr gets no blank line; so do Ctrl-D and Ctrl-C at the token prompt (then `stopped`) and the token prompt's `cannot ask`. Ctrl-D and Ctrl-C at a later question behave as on `main`: the prompt's line is left as it is and `stopped` starts with a newline on stderr. An undecodable answer at a later question ends that prompt's line where `input()` wrote it, unless the terminal's echoed Enter has already ended it (stdin, stdout and stderr on the terminal). The owner accepted this sender change under AIM-25 (2026-12-21).
3. **AIM-24 records.** The AIM-24 intent's title and Problem no longer list the "supergroup" garbling as a fix; its plan's Proof 1 names only O1, O2 and O3 under `redgreen`, and says the O4 tests pin leaks that `main` already hid.

## Constraints
- Python 3 standard library only.
- No change to what the service, `doctor` or the senders write, beyond where setup ends a prompt's line (O1, O2): a newline on stdout, stderr or the terminal, and `stopped` or `cannot ask` without a leading newline once their line has been ended. Ctrl-D and Ctrl-C at a later question print what `main` prints.

## Coverage
- Who: the owner and users of the public copy running `--setup` by hand, from `nohup`, cron or `ssh -T`.
- Trigger: `aim-tg-send --setup`.
- Main path: unchanged.
- Branches and failures: stdin unreadable at "Press Enter" (O1); stdin closed (`RuntimeError`, unchanged); undecodable token (O2).
- Business rules, data and states, limits: unchanged.
- Security and privacy: the token is never shown; the new test checks it.
- UI states: the `cannot ask (…)` line on a line of its own.

Flow: not needed: one branch of one prompt, covered by tests.
Usability: not needed: a command-line message.

## Out of scope
- Any other setup wording.
- Three terminal cases where an undecodable answer at a later question still leaves the program's line glued to the prompt, as on `main` (owner decision 2026-12-21, after the second review FAIL): the answer typed before the prompt appeared (its echo lands ahead of the prompt, which code cannot tell apart), terminal echo turned off (`stty -echo`), and stderr on a second terminal. A fourth of the same kind (owner decision 2026-12-21, after the fresh review): the answer ended by Ctrl-D instead of Enter; `input()` drops the line's last character before decoding, Enter or not, so code cannot tell the two apart.
- Ctrl-D or Ctrl-C at a later question ("Press Enter") when stdout and stderr go to different places: `stopped` keeps `main`'s leading newline, so one of them may show a blank line or the prompt left open (owner decision 2026-12-21, after the second fix-check FAIL of the fresh review: each attempt to end that line where it was shown broke another layout of stdin, stdout and stderr).

## Open questions
None.
