# agent-io-monitor: watches how much AI coding agents write to the SSD on this Ubuntu machine (and on macOS)

## What it does
Every minute it reads the Linux write counters of each AI coding agent (claude, codex, agy, antigravity, gemini, opencode, cursor-agent, hermes) and of the processes they start, keeps a local log, and sends a Telegram alert through the CoS bot when one agent writes faster than the threshold. It only reads `/proc` and `/sys` (on macOS: libproc, sysctl and ioreg, `agent_io_monitor/darwin.py`); it never stops, kills or changes an agent. A bug costs a missed alert (an SSD keeps wearing out unseen) or a false alarm on the owner's phone.

## Verify
- Unit: `python3 -m unittest discover -s tests -q`
- Build or lint: `python3 -m compileall -q agent_io_monitor tests` (no linter is installed on this machine)
- Live smoke (needs the real machine): `python3 -m agent_io_monitor once --seconds 10` prints a table of agents and exits 0.
- macOS: the same commands on a Mac run the macOS tests against the real kernel (`tests/test_darwin.py`, `tests/test_install_macos.py`) and skip the Linux-only ones; the live smoke there uses `/usr/bin/python3` (the agent's interpreter). A change to shared code needs both: the Linux suite on the Ubuntu machine (or in a Linux container), the macOS suite on a Mac.
- Owner-only or other-machine checks: none.
- Local CI: `.claude/verify.json` holds the unit and compile checks.
- Queue: `.claude/queue.json` names Plane project `AIM`.

## HARD: the main session does it directly, then hard-reviewer
- Attribution of writes to agents (`agent_io_monitor/attribution.py`) and the counters and process listing it reads (`procfs.py`, `darwin.py`): a wrong number is silent.
- Alert rules and thresholds (`agent_io_monitor/rules.py`) and anything that sends a message (`agent_io_monitor/notify.py`).

## MEDIUM: builder builds, reviewer reviews
- The service loop, log storage and retention, the systemd unit and its installer, the launchd installer (`install-macos.sh`), the CLI.

## EASY: transcriber or builder, no review
- README, wording of messages, report formatting from stored logs.

## Rules
- Never silently change a threshold, the agent list or the log format. Flag it and ask.
- Read-only toward other processes: no signals, no ptrace, no writes outside its own state folder (`~/.local/state/agent-io-monitor/`).
- Never put a token, chat id or command line argument of an agent into a log or a message; cmdlines can hold secrets. Only the program name, pid, working folder and open file paths.
- Stdlib only (Python 3), no new dependency.
- Git: personal identity `0xdchu`, repo `0xdchu/agent-io-monitor` (private). Branch per ticket (`aim-<n>-<slug>`), PR to `main`, merge after Verify, local CI and review pass. A merge publishes nothing; the systemd user unit runs the checkout, so restart it after a merge (`systemctl --user restart agent-io-monitor`). On a Mac the launchd agent runs a copy: run `./install-macos.sh` again after a merge.
- Tracker: Plane project `AIM`, English.

## Session state
- Work in progress lives in `HANDOFF.md` (gitignored). If it exists at session start, read it before anything else. Update it with `/handoff` before `/clear`; delete it once the goal is finished and recorded.
- Durable facts go in this file or, when they hold beyond this repo, in shared memory (a lesson PR); tasks in the tracker. `HANDOFF.md` holds only where the current goal stands.
