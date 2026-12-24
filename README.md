<p align="center"><img src="assets/banner-wide.svg" alt="agent-io-monitor: alert early when an AI coding agent writes too much to your SSD" width="100%"></p>

# agent-io-monitor

Watches how much each AI coding agent on this Ubuntu machine (or Mac, see [macOS](#macos)) writes to disk, and alerts you early (a desktop popup, Telegram or a webhook) when one of them starts wearing out the SSD. Antigravity (task logs rewritten in full every second) and Codex CLI (TRACE logs in SQLite) both shipped bugs like that in 2026.

Agents watched by default: `claude`, `codex`, `agy`, `antigravity`, `gemini`, `opencode`, `cursor-agent`, `hermes`, and `omlx-server` (an MLX LLM server whose SSD prompt cache can write hundreds of GB; same rules as the agents).

## Quick start
Requirements: `/usr/bin/python3` 3.9 or later (the service runs that one; standard library only, nothing to `pip install`), and either Linux with a systemd user session and per-thread I/O accounting (`/proc/<pid>/task/<tid>/io`, on by default in Ubuntu) or macOS.

```sh
git clone https://github.com/0xdchu/agent-io-monitor-public.git agent-io-monitor
cd agent-io-monitor
./install.sh                          # Linux (systemd user unit); on macOS: ./install-macos.sh
python3 -m agent_io_monitor doctor    # checks the counters, the state folder, the sender and the service
python3 -m agent_io_monitor test-alert
```

Without other setup alerts go to a desktop popup (on Ubuntu it needs `notify-send`: `sudo apt install libnotify-bin`); see [Senders](#senders) for Telegram or a webhook. Update with `git pull`, then run the installer again.

## How it counts
<img src="assets/feature-session.svg" alt="A session is the agent plus every process it starts, split into self and children" width="100%">

- Every 60 seconds it reads the kernel's per-thread `write_bytes` counters (bytes sent to storage, `/proc/<pid>/task/<tid>/io`). Unlike the per-process counter, these never include what dead children wrote, so nothing is counted twice.
- A **session** is one agent process plus every process it started. A process that detaches stays in its session until it exits. A background job whose shell already exited (`cmd &`) still joins when its session leader was seen in the session (and no other agent session has had processes in it, nor did when the job was first seen). An agent started by another agent (codex run from claude) is its own session.
- Each session is split into **self** (the agent's own threads) and **children** (the tools and builds it ran). A large `children` number usually means a build or install, not a bug in the agent itself.

## Alerts
<img src="assets/feature-alert.svg" alt="An alert when one session writes 2 GB/h or more averaged over 15 minutes" width="100%">
<img src="assets/feature-daily.svg" alt="A daily budget of 50 GB for all agents together" width="100%">

- One session writes ≥ 2 GB/h averaged over 15 minutes (it needs 15 minutes of samples first; the window is measured on the boot clock, which counts suspend but ignores clock changes, so setting the clock does not move an alert). The alert repeats at most every 6 hours while it lasts.
- All agents together write ≥ 50 GB in one local day (once per day).
- Sent through a sender (see Senders); a failed send is logged and retried at the next sample.
- A rate alert names the agent, its pid and working folder, the rate, how much came from the agent itself and from the processes it started, and the files the session holds open for writing. After the files it adds what to do:
  - a known agent bug, when a file matches it: Codex's TRACE logs in `~/.codex/logs_*.sqlite` ([openai/codex#28224](https://github.com/openai/codex/issues/28224), closed July 2026: update Codex to 0.145.0 or later, the first release with all its fixes), Antigravity's `task-*.log` rewritten in full every second while a background command prints output ([the report](https://discuss.ai.google.dev/t/bug-language-server-causes-extreme-disk-writes-when-terminal-commands-emit-frequent-r-progress-updates/178195));
  - when the processes it started wrote at least 80% of the window, that this is most likely a build, install or test; when the agent itself wrote at least 80%, to look at the agent's own logs and caches (also beside one known bug; at most three such lines in all);
  - the yearly volume at this rate (TB per year) and, when `AIM_SSD_TBW` is set to the drive's rated endurance in TB written (on the drive's datasheet, for example `600`), the share of it used per year;
  - the drive's wear, when SMART can be read (see [Drive wear](#drive-wear-smart)).

The daily alert ends with the same drive line.

## Drive wear (SMART)
Alerts, `report`, `test-alert` and `doctor` show how worn the drive already is, from `smartctl -j -H -A <drive>` ([smartmontools](https://www.smartmontools.org/): `brew install smartmontools`, `sudo apt install smartmontools`), for example `Drive (SMART): 3.8 TB written so far, 0% of its rated life used, spare 100%.`, with `(0.6% of the 600 TBW rating)` after the terabytes when `AIM_SSD_TBW` is set, and `; the drive reports: …` when the drive flags a problem.
- The figures, for an NVMe drive: data written so far (the drive's own count, 512,000-byte units), percentage used (the drive's estimate of its rated life used; it can pass 100%), available spare. For another drive only the health verdict is shown. No serial number is read or kept, and no SMART figure goes into the log.
- The drive: `AIM_SMART_DEVICE` when set (`/dev/nvme0n1`, or `disk0` on macOS); else the drive that holds the home folder (macOS: the APFS physical store of `/`; Linux: the whole disk under the home folder's file system, through partitions and device-mapper layers that each sit on one device). Btrfs, RAID or several drives: set `AIM_SMART_DEVICE`.
- macOS reads the internal SSD without root. On Linux `smartctl` usually needs root to open an NVMe drive; when it is refused the drive or its SMART data for permission, the monitor runs `sudo -n -k` with the same command once, which never asks for a password, ignores a cached sudo ticket and works only when you allow exactly that command. `doctor` prints the line to add with `sudo visudo -f /etc/sudoers.d/agent-io-monitor`, for example `you ALL=(root) NOPASSWD: /usr/sbin/smartctl -j -H -A /dev/nvme0n1`. It offers the line only for a `smartctl` that only root can change (the system's `/usr/sbin/smartctl`, not one in your home folder; a link to it is named by its target) and a plain user name (`<user>` for an all-capital one, which sudoers reads as an alias) and a plain drive path such as `/dev/nvme0n1` (not a `by-path` name, nor one in a folder a user can write to). Without the line the drive line is left out of alerts, and `doctor` says WARN; when the line is there but `smartctl` still fails as root, `doctor` gives its reason. A refused `sudo -n` may leave a line in the system log and, where sudo is set to mail on a refused command (`mail_badpass`, `mail_no_perms`), send a mail to root, at most once an hour from the service and once per `doctor`, `report` or `test-alert`; adding the line stops both. The monitor waits at most 10 s for each run, also one started by sudo; a `smartctl` running as root cannot be stopped by the monitor, so it may run on after that until it ends by itself.
- `doctor` says WARN only when the drive itself flags a problem (a critical warning bit, available spare below the drive's own threshold, a failed health check) or cannot be read; never FAIL. There is no wear alert.
- The service reads SMART when it builds an alert, at most once an hour (10 s limit per `smartctl` run).

Changing a threshold or the agent list is an owner decision (`agent_io_monitor/rules.py`, `agent_io_monitor/procfs.py`).

## Senders
The monitor hands each alert to a sender program: it runs `<sender> -` with the text on stdin; exit 0 means sent, anything else is logged with the last 300 characters of stderr and retried at the next sample. Three senders come with the checkout, in `senders/`; any program that follows the same rule works too.

Which sender is used, when `AIM_SEND` is not set:
1. `~/.local/bin/cos-tg-send`, when it exists (the owner's machine, unchanged);
2. else `senders/aim-desktop-send`, on macOS with `osascript`, else when `notify-send` is installed (a desktop popup, no setup);
3. else none: each alert is logged as not sent (`no sender: set AIM_SEND …`) and `doctor` reports FAIL.

`AIM_SEND`, when set, always wins. To point the service at a sender, run `systemctl --user edit agent-io-monitor` and add the lines below (the override survives `./install.sh`, which only replaces the main unit file); then `systemctl --user restart agent-io-monitor`, and check with `systemctl --user show agent-io-monitor -p Environment`.
```ini
[Service]
Environment=AIM_SEND=<your checkout>/senders/aim-tg-send
```
Check the whole path with `python3 -m agent_io_monitor test-alert` (prints `sent`, or the sender's reason).

The Telegram and webhook senders keep secrets in `~/.config/agent-io-monitor/*.env`. When such a file is open to group or others, the sender still sends and prints `warning: <file> is open to group or others: chmod 600 <file>`, and `doctor` shows `WARN config files`.

### Desktop popup (`aim-desktop-send`)
Shows the alert through `notify-send` (Ubuntu: `sudo apt install libnotify-bin`), or on macOS through `osascript`, even when Homebrew has installed `notify-send` there (a Notification Center banner; the text is passed as an argument, never as script). On Linux alerts stay on screen until dismissed (critical urgency) and the test message does not; on macOS how long any of them stays is the notification style set for Script Editor in System Settings, Notifications (Banners go away after a few seconds and stay in Notification Center; Alerts stay until dismissed). It needs a graphical session: on a server it exits 1 and the monitor logs it, so use Telegram or a webhook there.

### Telegram (`aim-tg-send`)
1. In Telegram, open `@BotFather`, send `/newbot`, give a display name, then a username that ends in `bot`. BotFather replies with the token (`123456789:AA…`). The token is a password: never paste it into a chat, a ticket, a commit or a shell command line.
2. Run `senders/aim-tg-send --setup`. It asks for the token (not shown) and checks it with Telegram, then asks you to say hello to the bot where the alerts should go (a private chat: press **Start**; a group: send `/start@<bot username>`; a group with topics: send it inside the topic), lists the chats that wrote to the bot, stores the one you pick and sends a test message. Everything goes into `~/.config/agent-io-monitor/telegram.env` (mode 600: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, and `TELEGRAM_THREAD_ID` for a topic). It ends by printing the two lines for `systemctl --user edit agent-io-monitor` (the `Environment=` line is quoted, so a checkout path with spaces works). A Telegram answer without `"ok": true`, and a redirect, count as not sent.

No chat listed? Send the hello again: Telegram keeps messages for 24 hours only. `HTTP 409` means another program already reads this bot (a webhook or another listener): create a separate bot for the monitor.

Common errors (printed by `test-alert`, and kept in `alerts.jsonl` for real alerts):
| Error | Fix |
|---|---|
| `HTTP 401 Unauthorized` | Wrong or revoked token: run `--setup` again. |
| `HTTP 400 Bad Request: chat not found` | Wrong chat id, or nobody pressed Start in the private chat: run `--setup` again. |
| `HTTP 400 Bad Request: message thread not found` | Wrong topic id, or the chat has no topics: fix or remove `TELEGRAM_THREAD_ID`. |
| `HTTP 403 Forbidden: bot was blocked by the user` / `bot was kicked` | Unblock the bot, or add it back to the group. |
| `HTTP 403 … not enough rights to send text messages` | Allow members (or the bot) to send messages in the group. |
| `send failed: URLError` | No network or DNS; the monitor retries at the next sample. |

Telegram's part of an error is shown with the token and the chat id replaced by `<token>` and `<chat id>` (a chat id of fewer than 5 digits is left as is), and with any control character escaped, so an error is always one line. When `--setup` cannot print its output (stdout on a full disk or closed), it exits 1 and says where the chat was stored; when it cannot ask a question (stdin or stdout closed), it stops with exit 1 before storing the chat and asks you to run it again in a terminal.

If the token leaks, send `/revoke` to `@BotFather` for this bot, then store the new token (`--setup` again).

### Webhook (`aim-webhook-send`): Slack, Discord, ntfy
Write `~/.config/agent-io-monitor/webhook.env` (the URL is a secret: keep the file mode 600):
```bash
mkdir -p ~/.config/agent-io-monitor
read -rsp "Webhook URL: " URL; echo
(umask 077; printf 'WEBHOOK_URL=%s\nWEBHOOK_FORMAT=slack\n' "$URL" > ~/.config/agent-io-monitor/webhook.env)
unset URL
```
`WEBHOOK_FORMAT` is `slack` (Slack incoming webhook), `discord` (Discord webhook; text cut at 2,000 characters) or `text` (the default: the text as a plain body, which ntfy takes, for example `https://ntfy.sh/<your topic>`). The URL must be `https://`; plain `http://` only to this machine: `localhost` (not `localhost.`, which goes to DNS), any `127.x.x.x` address (also short forms such as `127.1`) or `::1` (also `::ffff:127.0.0.1`). These local addresses never go through a configured proxy. Errors print the HTTP status, never the URL.

## Use
- Install or update the service: `./install.sh` from the checkout, in any folder (systemd user unit `agent-io-monitor`, runs that checkout, starts at login, restarts on failure). It asks systemd which folder the service runs now (drop-ins included, symlinks resolved). When that is another folder, a folder that no longer exists, or systemd cannot tell (for example a unit edited without `systemctl --user daemon-reload`), it stops and says so; `./install.sh --move` points the service at this checkout instead. If a drop-in in `~/.config/systemd/user/agent-io-monitor.service.d/` still sets another folder after the install, systemd names no folder, or its reload fails, the service is not restarted and the unit file is put back as it was before (removed on a first install; a copy that cannot be put back is kept and named) and loaded again; a drop-in that sets another folder is named. A folder name with a control character, a backslash or a space at the end is refused (systemd would read it differently).
- Status and log: `systemctl --user status agent-io-monitor`, `journalctl --user -u agent-io-monitor`.
- Measure by hand: `python3 -m agent_io_monitor once --seconds 30`.
- A day's totals: `python3 -m agent_io_monitor report [YYYY-MM-DD]` (today by default; exit 1 when there is no data), and the drive's wear as read now.
- Check the alert path: `python3 -m agent_io_monitor test-alert` (sends one test message through the sender).
- Check the setup: `python3 -m agent_io_monitor doctor`. One line per check, `OK`, `WARN` or `FAIL`: the per-thread write counters can be read, ASLR is on, the state folder can be written, which sender is used and why, whether a config file is open to group or others, whether the service is active, which agents run now, the drive's wear (never FAIL). It sends no message (on Linux a refused `sudo` for the drive row may mail root, see [Drive wear](#drive-wear-smart)). Exit 0 when nothing failed, 1 otherwise.
- Settings (environment): `AIM_AGENTS` (comma list), `AIM_SEND` (sender path), `AIM_STATE` (log folder), `AIM_SSD_TBW` (the drive's rated TB written, for the yearly share in alerts), `AIM_SMART_DEVICE` (the drive SMART is read from).
- Log: `~/.local/state/agent-io-monitor/` (`samples-YYYY-MM-DD.jsonl`, one line per minute with active sessions; `alerts.jsonl`), kept 30 days; `sessions.json` holds which agents (name, pid, start time) have been in each live session id. Command lines are never logged.

## macOS
The same monitor runs on macOS (checked on macOS 27.2, Apple silicon, with the system `/usr/bin/python3`): the same agents, alert rules, thresholds, senders and log files. Only the way it reads the machine differs:

| | Linux | macOS |
|---|---|---|
| Write counter | per thread, `/proc/<pid>/task/<tid>/io` `write_bytes` | per process, `proc_pid_rusage` `ri_logical_writes` |
| Process list, parent, group | `/proc/<pid>/stat` | `sysctl kern.proc.all` (every user's processes, as `ps`) |
| Session id | `/proc/<pid>/stat` | `getsid(pid)` |
| Working folder, open files | `/proc/<pid>/cwd`, `fd`, `fdinfo` | `proc_pidinfo` (this user's processes; given up after 2 s, see the limits) |
| Agent name | comm, argv | the same, argv from `sysctl kern.procargs2` (only the first two arguments are read, never kept) |
| Pid counter (reused session ids) | `/proc/sys/kernel/ns_last_pid` | the pid of a `/usr/bin/true` started before and after each listing (macOS hands out pids in order) |
| Whole disk | `/sys/block/*/stat` | `ioreg` block storage statistics, disk images left out |
| Network and FUSE mounts | `/proc/self/mounts` | `getfsstat` (cached figures, never asks a hung mount) |
| Boot id, steady clock | `boot_id`, `CLOCK_BOOTTIME` | `kern.bootsessionuuid`, `CLOCK_MONOTONIC` (counts sleep on macOS) |
| Service | systemd user unit, `./install.sh` | launchd user agent `com.0xdchu.agent-io-monitor`, `./install-macos.sh` |

The macOS counter, checked on this Mac: each write to a file counts when it is made, for the process that made it, also into a file kept open that the system writes out later, and through `mmap` (there only the first write to each page: a mapped file rewritten over and over counts about its size, 36 MB for 120 MB of rewrites of a 40 MB file); what a reaped child wrote is never added to its parent; an `exec` keeps the count; `/dev/null` counts nothing. So nothing is counted twice, and there is no ASLR check. (The other macOS counter, `ri_diskio_byteswritten`, counted 0 for 80 MB written into files kept open: a leaking log, the main thing to catch.)

- Install or update: `./install-macos.sh` from the checkout, in any folder. macOS privacy protection keeps a background `python3` out of Documents, Desktop, Downloads and iCloud Drive (it fails with `No module named agent_io_monitor`), so the agent runs a copy of `agent_io_monitor/` and `senders/` in `~/Library/Application Support/agent-io-monitor/app`. **Run it again after every `git pull`.** It refuses to switch to another checkout without `--move`, as `install.sh` does.
- Status and log: `launchctl print gui/$(id -u)/com.0xdchu.agent-io-monitor`, `~/Library/Logs/agent-io-monitor/agent-io-monitor.log` (not rotated: the service logs a line at start and on errors only).
- Restart: `launchctl kickstart -k gui/$(id -u)/com.0xdchu.agent-io-monitor`. Remove: `launchctl bootout gui/$(id -u)/com.0xdchu.agent-io-monitor`, then delete the plist in `~/Library/LaunchAgents/` and `~/Library/Application Support/agent-io-monitor/`.
- Set `AIM_SEND` for the agent: add it under `EnvironmentVariables` in the plist (`/usr/libexec/PlistBuddy -c "Add :EnvironmentVariables:AIM_SEND string <path>" ~/Library/LaunchAgents/com.0xdchu.agent-io-monitor.plist`), then `launchctl bootout` and `launchctl bootstrap gui/$(id -u) <plist>`, or run `./install-macos.sh` again. The installer keeps every setting under `EnvironmentVariables` and only replaces `AIM_CHECKOUT`.
- The log's `start` field is the process start time in microseconds of wall time on macOS (clock ticks since boot on Linux); either way it only names a process together with its pid.

macOS limits, in addition to those below:
- The counter counts writes as the program makes them, not what reaches the drive: a program that rewrites the same bytes over and over counts every rewrite (1 MB rewritten 5 times a second counted 49 MB in 10 s, with nothing reaching the drive yet), so on a Mac such a program can raise an alert that Linux, which counts what is written back, would not.
- The first write to each 16 KB page that was not already waiting to be written counts the whole page, whatever its size: each new small file counts at least 16 KB (30,000 new files of 1,000 bytes counted 515 MB; Linux, about 4 KB a file: some 120 MB), and so do small appends each flushed to the drive before the next (3,000 appends of 100 bytes, each followed by `fsync`, counted 49.5 MB). So a large install (`npm install` and the like) run by an agent can raise a false alert on a Mac. Accepted (owner decision 2026-12-17): missing a leaking log costs more than one extra alert.
- Writes to external drives (USB, Thunderbolt) are not counted for any agent: the macOS counter leaves them out, and no other per-process counter has them. The whole-disk total does include them. Accepted (owner decision 2026-12-21): the monitor guards the internal drive.
- Reading a process's working folder and open files makes macOS check each file on its own file system, which can hang when that is a network mount that no longer answers. Each such read is given up after 2 seconds: that process then shows `?` and no files, and is not read that way again for as long as it runs (owner decision 2026-12-21). The read left waiting holds one thread until the mount answers.
- Agent names match case-sensitively, as on Linux: a desktop app whose binary is capitalised (`Claude`, `Codex`, `Cursor`) is not an agent, so only the command-line agents are watched (owner decision 2026-12-17).
- Working folders and open files of another user's processes cannot be read (`?`, no files listed); their counters are hidden, as on Linux.
- Zombies (exited, not yet reaped) are not listed: macOS gives no session id for them. They write nothing.
- A Python agent is matched by its script's name also when macOS runs it as `…/Python.app/Contents/MacOS/Python <script>`.
- When the whole-disk total cannot be read (`ioreg` failing before a first good read), that sample's `disk` is 0 and the next is measured from the last known total.
- A process's last minute of writes before it exits is not counted, as on Linux; but writes of threads that ended earlier are (the counter is per process).
- A reused session id is noticed through the pid counter as on Linux, but macOS hands out at most 99,999 pids before it goes round: more than that between two samples (some 1,700 new processes a second) would go unnoticed. Start times use the wall clock: a child started after a backward clock step can look older than its parent, and is then taken for unrelated; that child and what it starts are counted for no agent, for as long as they run.
- Alert files in privacy-protected folders cannot be `stat`ed by the background agent; they follow by write offset.
- Whether a desktop banner shows depends on the notification settings for Script Editor (osascript's notifications appear under it).

## Limits
- Threads and processes that live less than one minute (short build steps, quick commands) are not counted, nor what a thread writes in its last minute before exiting. A runaway agent writes continuously from long-lived threads, which is what this catches.
- `write_bytes` is what the kernel sends to storage, not the SSD's physical NAND writes (that needs SMART and root).
- Writes made while the monitor is down are not counted.
- Threads whose counters the kernel hides (another user's processes, a zombie, a setuid program) count nothing while hidden; when they show again they count from their last seen value, or only from then on if they were never readable.
- After an `exec`, a process's threads count only from the next sample (detected by the new stack address). This needs ASLR, the Ubuntu default: with ASLR off for the machine (`kernel.randomize_va_space=0`, the service then logs a warning) or for one process (`setarch -R`), an exec from a non-main thread can be counted twice (accepted limit).
- A background process whose parent and session leader both exited before any sample saw them, or whose session has held more than one agent's processes (at the same time or one after the other, also after the other agent exits; an agent counts as having been in the session it was started from, or, when the monitor saw its process before it became that agent, the session that process was in then, unless a process started after the agent's own, and not seen at the earlier sample, has that session's number by then (the session had ended, and the number leads an unrelated one); a crash or kill of the service between those two samples forgets it, and a background process the agent left in that session may then be counted for the session's other agent; a clean stop or restart keeps it), is not counted.
- Which agents have been in each session id is kept in `sessions.json` in the state folder, so a restart of the service in the same boot keeps it; a reboot forgets it. On a clean stop (SIGTERM: `systemctl --user stop` or `restart`) the service also saves its last listing there (process id, start time and session id of each process, nothing else), which the first sample after the next start uses; a crash, `kill -9`, an out-of-memory kill or a power loss saves nothing. The file is capped at 1 MiB (about 17,000 session ids at the 60 bytes each of a real file; parsing a hand-made file of that size stays far under the unit's 100 MB memory limit): a bigger one is not parsed (at most one byte past the cap is read) and the service starts empty with one warning. The service never writes a file over the cap: a stop whose listing would pass it saves without the listing, and a state whose session ids alone pass it keeps the lowest-numbered ids that fit and logs once how many it kept (the history of the others is forgotten at the next start). Which process belongs to which agent is rebuilt from the running processes after a restart, so a background process whose parent and session leader both exited before the restart is not counted.
- An agent first seen already as an agent (for example at the service's start) is taken to have started every process in the session ids that it, or a process under it, leads: a background process that was already there before it became that agent is counted for it.
- An agent that is first seen after the process that started it has already exited has no known starting session id; a background process it left there may be counted for the outer agent.
- A reused session id is noticed through the kernel's pid counter, read before and after each listing; more than `pid_max` (4,194,304) pids handed out between two samples would go unnoticed, also for a leader that exits right after a listing (on this machine about 2 pids a second are handed out; a whole turn within one sample would take some 70,000 new processes a second). When a process `exec`s into an agent while a session it leads (or one its child shell leads) holds a detached process that was already there, or first seen in the same sample, that session is closed to the agent: no background process that shows up there later is counted for it, the agent's own included, also after the agent exits; the agent's direct children, and theirs, are counted. The service forgets these takeovers on a restart, and does not see one that happens between its last sample before a stop and its first sample after the start: such an agent counts as first seen as an agent. A leader whose session id was handed out while that listing ran (between the counter's two reads; when the first read fails, since the last sample), and that exits within the moment between being listed and being checked again, is recorded as that id's leader only when another process of that session, started before the listing began, is still in it at that check; otherwise a background process that shows up there later is not counted. A new process whose parent's pid was handed out while that listing ran, and whose parent exits within that same moment (or whose parent itself started in the same clock tick, after the listing began; a parent that only moved to another session is still its parent), is counted for no agent in that sample, and its session id is treated as one the listed parent's agent has been in; at the next sample it is matched again, so it may stay uncounted (for good when its parent has exited).
- An unexpected read error in `/proc` (too many open files, out of memory) skips that sample; the next one covers both minutes.
- Alerts list the files the session holds open for writing, most recently modified first; `stat` runs with a 2-second deadline so a hung network mount cannot block the monitor, files on network and FUSE mounts are checked after local ones, and files not checked in time follow by write offset. At most 16 `stat` threads run per alert and 64 in all, so retried alerts on a hung mount cannot pile up threads; once 64 are blocked, files are listed by write offset alone.

## Develop
- `python3 -m unittest discover -s tests -q` (on macOS the Linux-only tests are skipped, and the macOS ones run against the real kernel; on Linux the reverse)
- `python3 -m compileall -q agent_io_monitor tests`

## Brand
Logo, banners and the pictures above are in `assets/`, in three colours: navy `#14213D`, amber `#FCA311`, mist `#E5E5E5`. `python3 assets/make_assets.py .` rewrites the SVGs; the PNGs (`logo-512.png`, `social-dark.png` and `social-light.png` at 1280×640 for the GitHub social preview, `banner-wide.png` at 1500×500) are those SVGs rendered at their own size.

## License
Apache License 2.0, see `LICENSE`.
