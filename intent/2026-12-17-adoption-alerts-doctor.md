---
status: shipped (PR #19)  # draft → approved → planned → building → verified → shipped (PR #n)
---
# Easier to adopt: alerts that work out of the box, a self-check, and alerts that say what to do
Plane AIM-19. GitHub issue #20. Owner request 2026-12-17: "besides detecting abnormal reads and writes, what features should we add to make it easier to adopt?" (translated); the owner approved the recommendation (senders and an out-of-the-box default, a `doctor` command, alerts that say what to do) the same day. Configurable thresholds were left for a separate owner decision.

## Problem
The public copy is hard to adopt. Someone who clones it gets no alert at all until they finish a seven-step Telegram setup, because the default sender exists only on the owner's machine; nothing tells them whether the monitor is working; and an alert names files and rates but not what they mean or what to do.

## Outcome
1. **Senders ship with the repo.** Three senders that follow the existing contract (`<sender> -`, the text on stdin, exit 0 means sent, any other exit leaves a reason in stderr) are in the checkout: a desktop popup (through `notify-send`), Telegram, and a generic webhook whose format the user sets to `slack`, `discord` or `text` (a plain-text POST, as ntfy takes; the default). Text longer than a channel's cap is cut and ends with `…`. Each, given a fake transport, sends the text it read and exits 0, and on a refused or failed send exits non-zero with a reason that never contains the token or the webhook URL.
2. **An out-of-the-box default.** With `AIM_SEND` unset, the monitor uses, in order: the owner's existing `~/.local/bin/cos-tg-send` when it exists (the owner's machine behaves as before), else the bundled desktop sender when `notify-send` is on the PATH, else no sender; with no sender, a send fails with a message that names `AIM_SEND` and the README, and monitoring goes on as today. `AIM_SEND` set always wins.
3. **Telegram setup in one command.** The bundled Telegram sender has a setup mode that asks for the token without echoing it, checks it with Telegram, stores it in a file only the user can read, lists the chats (and topics) that wrote to the bot, saves the one the user picks, and sends a test message; on a wrong token, no chat found, or a bot already read by another program it says what to do and stores nothing it could not check. It ends by printing the line that points the service at this sender.
4. **A `doctor` command** prints one line per check, each `OK`, `WARN` or `FAIL`, and exits 0 when no check failed and 1 otherwise. Checks: per-thread write counters are readable (FAIL when not, as on a system without Linux `/proc`); ASLR is on (the kernel setting `kernel.randomize_va_space`: 1 or 2 is OK, 0 or unreadable is WARN); the state folder is writable; which sender will be used and why (FAIL when none, or when it is missing or not executable); whether the systemd user service is active (WARN when not, or when systemd cannot be asked); and which agents are running now (names and counts only). It sends nothing and writes nothing outside the state folder.
5. **Alerts say what to do.** A rate alert adds, after the file list:
   - for a written file whose path matches a known agent bug (matched by name, not by watching the writes), one line naming the bug and the fix: Codex's TRACE logging into `~/.codex/logs_*.sqlite` (and its `-wal`/`-shm` files) (openai/codex#28224), and Antigravity's `task-*.log` (any folder, in an `agy` or `antigravity` session) rewritten in full every second while a background command prints output; each bug is named once;
   - otherwise (no known bug matched), when the processes the agent started (the alert's "children" bytes) wrote at least 80% of the window's bytes, a line saying this is most likely a build or install rather than an agent bug; when the agent's own threads ("self") wrote at least 80%, a line pointing at the agent's own logs and caches;
   - a line with the yearly volume at the alert's 15-minute rate (TB per 365-day year), and, when the user has set the drive's rated endurance (`AIM_SSD_TBW`, in TB), the share of that rating per year.
   Alerts stay in Vietnamese, like today's.
6. **The README** says how to pick and set up each sender, how to run `doctor`, and what the new alert lines mean.

## Constraints
- Python 3 standard library only; no new dependency.
- Read-only toward agents; the service writes only in its state folder. Setup writes only `~/.config/agent-io-monitor/`.
- Thresholds, the agent list and the log format do not change.
- The monitor package itself talks to no host; only a sender (a separate program the user chose) does.

## Coverage
- Who: a new user who cloned the public copy; the owner (whose machine must keep sending through `cos-tg-send`); the desktop notifier; Telegram's Bot API; a webhook host the user chose; systemd (user manager).
- Trigger: an alert is due (service), a user runs `doctor`, `test-alert` or the Telegram setup by hand.
- Main path: alert due → sender chosen (Outcome 2) → text with the new lines (Outcome 5) → sender delivers → exit 0 → logged as sent.
- Branches and failures:
  - No sender found, sender missing or not executable: logged as not sent with the reason, retried at the next sample (as today); `doctor` reports FAIL.
  - Desktop sender with no graphical session (a server): the notifier fails, the sender exits non-zero, retried.
  - Webhook host refuses or is unreachable: non-zero with the HTTP status or error class, never the URL.
  - Telegram setup: token rejected (401) → asks again, nothing stored; no chat found → says to send `/start` and retries on Enter; HTTP 409 → says another program reads this bot and to use a separate bot; the user quits (Ctrl-C or EOF) → exits non-zero, keeps what was already checked and stored.
  - `doctor` on a machine without systemd, or not Linux: the counters check is FAIL, the ASLR and service checks are WARN, each with the reason; it never crashes.
  - Several known-bug files open at once: each known bug is named once.
- Business rules: `AIM_SEND`, when set, is used as is; the owner's `cos-tg-send` stays first when it exists; a token or webhook URL never appears in a log, an alert, stderr or `doctor` output; `doctor` never sends a message.
- Data and states: `~/.config/agent-io-monitor/telegram.env` (token, chat id, topic id) and `webhook.env` (URL, format), mode 0600; no new file in the state folder; the alert log keeps its format.
- Security and privacy: secrets stay in files only the user can read; a sender prints no secret; the webhook sender refuses a plain `http://` URL except to `localhost`, `127.0.0.1` or `::1`; hosts: `api.telegram.org` (Telegram sender only) and the configured webhook host (webhook sender only); no command-line argument of an agent is read into a message.
- UI states: CLI and notification text. `doctor`: lines `OK|WARN|FAIL <check>: <detail>`, exit 0 or 1. Senders: silent on success, exit 0; a one-line reason on stderr and exit 1 on failure, exit 2 on wrong usage. Telegram setup: prompts, a numbered chat list, `sent` at the end, the service line to add.
- Limits: a send times out after 30 s; Telegram text capped at 4,000 characters, Discord at 2,000, desktop at 2,000; the new lines add at most 3 lines to an alert (two known bugs, or one other hint, plus the yearly line); the whole `doctor` run finishes within 10 s (each outside call has a 5 s timeout).

Flow: not needed: one choice of sender (three ordered cases, listed under Outcome 2) and independent checks; each branch is listed under Coverage and covered by unit tests.
Usability: not needed: a command-line tool and notification text, no screen.

## Out of scope
- Configurable thresholds (`AIM_RATE_GBPH`, `AIM_DAILY_GB`): a separate owner decision.
- English alert text.
- macOS support, packaging (`pipx`), a periodic digest or heartbeat, JSON or Prometheus export.
- Changing how writes are counted or when alerts fire.
- Syncing the public copy (an owner step after the merge, as before).

## Open questions
None.
