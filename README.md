<p align="center"><img src="assets/banner-wide.svg" alt="agent-io-monitor: alert early when an AI coding agent writes too much to your SSD" width="100%"></p>

# agent-io-monitor

Watches how much each AI coding agent on this Ubuntu machine writes to disk, and sends a Telegram alert early when one of them starts wearing out the SSD. Antigravity (task logs rewritten in full every second) and Codex CLI (TRACE logs in SQLite) both shipped bugs like that in 2026.

Agents watched by default: `claude`, `codex`, `agy`, `antigravity`, `gemini`, `opencode`, `cursor-agent`, `hermes`.

## How it counts
<img src="assets/feature-session.svg" alt="A session is the agent plus every process it starts, split into self and children" width="100%">

- Every 60 seconds it reads the kernel's per-thread `write_bytes` counters (bytes sent to storage, `/proc/<pid>/task/<tid>/io`). Unlike the per-process counter, these never include what dead children wrote, so nothing is counted twice.
- A **session** is one agent process plus every process it started. A process that detaches stays in its session until it exits. A background job whose shell already exited (`cmd &`) still joins when its session leader was seen in the session (and no other agent session has had processes in it, nor did when the job was first seen). An agent started by another agent (codex run from claude) is its own session.
- Each session is split into **self** (the agent's own threads) and **children** (the tools and builds it ran). A large `children` number usually means a build or install, not a bug in the agent itself.

## Alerts (Telegram, CoS topic)
<img src="assets/feature-alert.svg" alt="An alert when one session writes 2 GB/h or more averaged over 15 minutes" width="100%">
<img src="assets/feature-daily.svg" alt="A daily budget of 50 GB for all agents together" width="100%">

- One session writes ≥ 2 GB/h averaged over 15 minutes (it needs 15 minutes of samples first; the window is measured on the boot clock, which counts suspend but ignores clock changes, so setting the clock does not move an alert). The alert repeats at most every 6 hours while it lasts.
- All agents together write ≥ 50 GB in one local day (once per day).
- Sent through `~/.local/bin/cos-tg-send`; a failed send is logged and retried at the next sample.

Changing a threshold or the agent list is an owner decision (`agent_io_monitor/rules.py`, `agent_io_monitor/procfs.py`).

## Telegram setup (from a new bot)
This machine already sends through the CoS bot (`~/.local/bin/cos-tg-send`). Follow these steps on a new machine, or to send alerts through a bot of their own. The token is a password: never paste it into a chat, a ticket, a commit or a shell command line.

1. **Create the bot.** In Telegram, open `@BotFather`, send `/newbot`, give a display name, then a username that ends in `bot`. BotFather replies with the token (`123456789:AA…`). Copy it.
2. **Store the token** in a file only you can read (the prompt keeps it out of the shell history):
   ```bash
   mkdir -p ~/.config/agent-io-monitor
   read -rsp "Bot token: " TOKEN; echo
   (umask 077; printf 'TELEGRAM_BOT_TOKEN=%s\n' "$TOKEN" > ~/.config/agent-io-monitor/telegram.env)
   unset TOKEN
   ```
3. **Say hello to the bot** where the alerts should go:
   - Private chat: open the bot and press **Start**.
   - Group: add the bot, then send `/start@<bot username>` in the group (by default a bot in a group only sees commands and mentions).
   - Group with topics: send that command inside the topic.
4. **Find the chat id** (and the topic id). This reads the bot's recent messages:
   ```bash
   python3 - <<'EOF'
   import json, os, urllib.request
   env = dict(l.strip().split("=", 1) for l in open(os.path.expanduser("~/.config/agent-io-monitor/telegram.env")) if "=" in l)
   url = f"https://api.telegram.org/bot{env['TELEGRAM_BOT_TOKEN']}/getUpdates"
   for u in json.load(urllib.request.urlopen(url, timeout=30))["result"]:
       m = u.get("message") or u.get("channel_post") or {}
       c = m.get("chat", {})
       print("chat id:", c.get("id"), c.get("type"), c.get("title") or c.get("username"), "| topic id:", m.get("message_thread_id"))
   EOF
   ```
   A group's id starts with `-100`. Add the values to the file (leave out the topic line for a private chat or a group without topics):
   ```bash
   echo 'TELEGRAM_CHAT_ID=<chat id>' >> ~/.config/agent-io-monitor/telegram.env
   echo 'TELEGRAM_THREAD_ID=<topic id>' >> ~/.config/agent-io-monitor/telegram.env
   ```
   Nothing printed? Send the message of step 3 again: Telegram keeps updates for 24 hours only. An `HTTP Error 409` means another program already reads this bot (a webhook or a listener such as the CoS one); use a separate bot for the monitor.
5. **Install a sender.** The monitor runs `<sender> -` with the alert text on stdin; exit 0 means sent, anything else is logged with the last 300 characters of stderr and retried at the next sample. Save this as `~/.local/bin/aim-tg-send`, then `chmod 700 ~/.local/bin/aim-tg-send`:
   ```python
   #!/usr/bin/env python3
   """Post stdin to Telegram. Usage: aim-tg-send -  (exit 0 = sent). Never prints the token."""
   import json, os, sys, urllib.error, urllib.parse, urllib.request

   ENV = os.path.expanduser("~/.config/agent-io-monitor/telegram.env")

   def main():
       if sys.argv[1:] != ["-"]:
           sys.exit("usage: aim-tg-send -")
       text = sys.stdin.read().strip()[:4000]  # Telegram's limit is 4096 characters
       if not text:
           sys.exit("empty message, nothing sent")
       conf = dict(l.strip().split("=", 1) for l in open(ENV, encoding="utf-8") if "=" in l)
       missing = [k for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID") if not conf.get(k)]
       if missing:
           sys.exit(f"missing in {ENV}: {', '.join(missing)}")
       data = {"chat_id": conf["TELEGRAM_CHAT_ID"], "text": text, "disable_web_page_preview": "true"}
       if conf.get("TELEGRAM_THREAD_ID"):
           data["message_thread_id"] = conf["TELEGRAM_THREAD_ID"]
       url = f"https://api.telegram.org/bot{conf['TELEGRAM_BOT_TOKEN']}/sendMessage"
       try:
           with urllib.request.urlopen(url, urllib.parse.urlencode(data).encode(), timeout=30) as r:
               json.load(r)
       except urllib.error.HTTPError as e:
           try:
               why = json.load(e).get("description", "")
           except ValueError:
               why = ""
           sys.exit(f"telegram refused: HTTP {e.code} {why}")
       except (OSError, ValueError) as e:
           sys.exit(f"send failed: {type(e).__name__}")

   main()
   ```
6. **Send a test message** from the repo folder. It prints `sent` and the message arrives:
   ```bash
   cd <your checkout of agent-io-monitor>
   AIM_SEND="$HOME/.local/bin/aim-tg-send" python3 -m agent_io_monitor test-alert
   ```
7. **Point the service at the sender.** Run `systemctl --user edit agent-io-monitor` and add the lines below; the override survives `./install.sh`, which only replaces the main unit file. Then `systemctl --user restart agent-io-monitor`, and check with `systemctl --user show agent-io-monitor -p Environment`.
   ```ini
   [Service]
   Environment=AIM_SEND=%h/.local/bin/aim-tg-send
   ```

Common errors (printed by `test-alert`, and kept in `alerts.jsonl` for real alerts):
| Error | Fix |
|---|---|
| `HTTP 401 Unauthorized` | Wrong or revoked token: store it again (step 2). |
| `HTTP 400 Bad Request: chat not found` | Wrong chat id, or nobody pressed Start in the private chat (steps 3 and 4). |
| `HTTP 400 Bad Request: message thread not found` | Wrong topic id, or the chat has no topics: fix or remove `TELEGRAM_THREAD_ID`. |
| `HTTP 403 Forbidden: bot was blocked by the user` / `bot was kicked` | Unblock the bot, or add it back to the group. |
| `HTTP 403 … not enough rights to send text messages` | Allow members (or the bot) to send messages in the group. |
| `send failed: URLError` | No network or DNS; the monitor retries at the next sample. |

If the token leaks, send `/revoke` to `@BotFather` for this bot, then store the new token (step 2).

## Use
- Install or update the service: `./install.sh` from the checkout, in any folder (systemd user unit `agent-io-monitor`, runs that checkout, starts at login, restarts on failure). It asks systemd which folder the service runs now (drop-ins included, symlinks resolved). When that is another folder, a folder that no longer exists, or systemd cannot tell (for example a unit edited without `systemctl --user daemon-reload`), it stops and says so; `./install.sh --move` points the service at this checkout instead. If a drop-in in `~/.config/systemd/user/agent-io-monitor.service.d/` still sets another folder after the install, the service is not restarted and the drop-in is named. A folder name with a control character, a backslash or a space at the end is refused (systemd would read it differently).
- Status and log: `systemctl --user status agent-io-monitor`, `journalctl --user -u agent-io-monitor`.
- Measure by hand: `python3 -m agent_io_monitor once --seconds 30`.
- A day's totals: `python3 -m agent_io_monitor report [YYYY-MM-DD]` (today by default; exit 1 when there is no data).
- Check the Telegram path: `python3 -m agent_io_monitor test-alert`.
- Settings (environment): `AIM_AGENTS` (comma list), `AIM_SEND` (sender path), `AIM_STATE` (log folder).
- Log: `~/.local/state/agent-io-monitor/` (`samples-YYYY-MM-DD.jsonl`, one line per minute with active sessions; `alerts.jsonl`), kept 30 days; `sessions.json` holds which agents (name, pid, start time) have been in each live session id. Command lines are never logged.

## Limits
- Threads and processes that live less than one minute (short build steps, quick commands) are not counted, nor what a thread writes in its last minute before exiting. A runaway agent writes continuously from long-lived threads, which is what this catches.
- `write_bytes` is what the kernel sends to storage, not the SSD's physical NAND writes (that needs SMART and root).
- Writes made while the monitor is down are not counted.
- Threads whose counters the kernel hides (another user's processes, a zombie, a setuid program) count nothing while hidden; when they show again they count from their last seen value, or only from then on if they were never readable.
- After an `exec`, a process's threads count only from the next sample (detected by the new stack address). This needs ASLR, the Ubuntu default: with ASLR off for the machine (`kernel.randomize_va_space=0`, the service then logs a warning) or for one process (`setarch -R`), an exec from a non-main thread can be counted twice (accepted limit).
- A background process whose parent and session leader both exited before any sample saw them, or whose session has held more than one agent's processes (at the same time or one after the other, also after the other agent exits; an agent counts as having been in the session it was started from, or, when the monitor saw its process before it became that agent, the session that process was in then, unless a process started after the agent's own, and not seen at the earlier sample, has that session's number by then (the session had ended, and the number leads an unrelated one); a crash or kill of the service between those two samples forgets it, and a background process the agent left in that session may then be counted for the session's other agent; a clean stop or restart keeps it), is not counted.
- Which agents have been in each session id is kept in `sessions.json` in the state folder, so a restart of the service in the same boot keeps it; a reboot forgets it. On a clean stop (SIGTERM: `systemctl --user stop` or `restart`) the service also saves its last listing there (process id, start time and session id of each process, nothing else), which the first sample after the next start uses; a crash, `kill -9`, an out-of-memory kill or a power loss saves nothing. The file is capped at 4 MiB (about 135,000 listed processes): a bigger one is not parsed (at most one byte past the cap is read) and the service starts empty with one warning, and a stop whose listing would pass the cap saves without it. Which process belongs to which agent is rebuilt from the running processes after a restart, so a background process whose parent and session leader both exited before the restart is not counted.
- An agent first seen already as an agent (for example at the service's start) is taken to have started every process in the session ids that it, or a process under it, leads: a background process that was already there before it became that agent is counted for it.
- An agent that is first seen after the process that started it has already exited has no known starting session id; a background process it left there may be counted for the outer agent.
- A reused session id is noticed through the kernel's pid counter, read before and after each listing; more than `pid_max` (4,194,304) pids handed out between two samples would go unnoticed, also for a leader that exits right after a listing (on this machine about 2 pids a second are handed out; a whole turn within one sample would take some 70,000 new processes a second). When a process `exec`s into an agent while a session it leads (or one its child shell leads) holds a detached process that was already there, or first seen in the same sample, that session is closed to the agent: no background process that shows up there later is counted for it, the agent's own included, also after the agent exits; the agent's direct children, and theirs, are counted. The service forgets these takeovers on a restart, and does not see one that happens between its last sample before a stop and its first sample after the start: such an agent counts as first seen as an agent. A leader whose session id was handed out while that listing ran (between the counter's two reads; when the first read fails, since the last sample), and that exits within the moment between being listed and being checked again, is recorded as that id's leader only when another process of that session, started before the listing began, is still in it at that check; otherwise a background process that shows up there later is not counted. A new process whose parent's pid was handed out while that listing ran, and whose parent exits within that same moment (or whose parent itself started in the same clock tick, after the listing began; a parent that only moved to another session is still its parent), is counted for no agent in that sample, and its session id is treated as one the listed parent's agent has been in; at the next sample it is matched again, so it may stay uncounted (for good when its parent has exited).
- An unexpected read error in `/proc` (too many open files, out of memory) skips that sample; the next one covers both minutes.
- Alerts list the files the session holds open for writing, most recently modified first; `stat` runs with a 2-second deadline so a hung network mount cannot block the monitor, files on network and FUSE mounts are checked after local ones, and files not checked in time follow by write offset. At most 16 `stat` threads run per alert and 64 in all, so retried alerts on a hung mount cannot pile up threads; once 64 are blocked, files are listed by write offset alone.

## Develop
- `python3 -m unittest discover -s tests -q`
- `python3 -m compileall -q agent_io_monitor tests`

## Brand
Logo, banners and the pictures above are in `assets/`, in three colours: navy `#14213D`, amber `#FCA311`, mist `#E5E5E5`. `python3 assets/make_assets.py .` rewrites the SVGs; the PNGs (`logo-512.png`, `social-dark.png` and `social-light.png` at 1280×640 for the GitHub social preview, `banner-wide.png` at 1500×500) are those SVGs rendered at their own size.

## License
Apache License 2.0, see `LICENSE`.
