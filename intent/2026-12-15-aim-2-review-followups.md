---
status: shipped (PR #2)   # draft → approved → planned → building → verified → shipped (PR #n)
---
# AIM-1 review follow-ups: alert files, nested-agent orphans, clock steps
Plane AIM-2. The final AIM-1 review (PASS at 66b0513) left six realistic MINORs; owner decision 2026-12-15: file them in AIM-2, then "continue with AIM-2" (translated). The parent intent is `2026-12-15-agent-write-monitor.md`; its thresholds, agent list and log format do not change.

## Problem
Three behaviours fall short of the parent intent: a rate alert can leave out the file being written when a session holds more than 200 writable files (SQLite files, written with pwrite, sit at offset 0 and were cut first); an orphan of a nested agent is credited to the outer session once the nested agent exits; and a wall-clock step changes when an alert fires. Three plan and test details are out of date.

## Outcome
1. A rate alert lists the most recently modified writable files of the session even when it holds thousands of writable files; a file at offset 0 is not dropped for a cap, local files are checked before files on network and FUSE mounts, and a hung network file still cannot block the monitor for more than the 2 s deadline.
2. A process in a session id that has held processes of more than one agent session (counting the session whose member led it, also when that leader exited before a sample saw both together) never joins any session through that session id, also after the other agent exits, until that session id disappears.
3. The 15-minute rate window is measured with the boot clock (`CLOCK_BOOTTIME`: counts suspend, ignores clock changes): a wall-clock step (NTP, manual change) neither delays nor brings forward a rate alert, and a suspend counts in the window as before. Repeat spacing and the daily total keep wall time, since they are restored from the log after a restart.
4. The AIM-1 plan names the right tests in Guardrail 13 and the full disk-skip list in Design; the read-error test goes through `snapshot()` without patching a private function.

## Constraints
- Python 3 standard library only; no new dependency; read-only toward agents.
- No change to thresholds, the agent list, the log format or the alert text.

## Coverage
- Who: the owner (reads alerts); the monitor service.
- Trigger: each 60 s sample (Outcomes 2 and 3) and each rate alert (Outcome 1).
- Main path: snapshot, attribute, evaluate over the boot-clock window, rank the session's files for the alert.
- Branches and failures:
  - A session with more than 200 writable files: all are ranked by mtime within the deadline.
  - Hung `stat()` on a network mount: workers block, the deadline holds, the rest fall back to offset order.
  - A nested agent exits while its orphan lives in a shared session id: the orphan stays out.
  - Wall clock steps back or forward between samples: the window keeps its real length.
  - The machine suspends: the sleep counts in the window, so writes before and after it are not read as one 15-minute burst.
  - A shell starts a nested agent in the background and exits before a sample sees both sessions: its session id is still mixed.
- Business rules: unchanged from the parent intent (2 GB/h over 15 min, repeat 6 h, 50 GB per day).
- Data and states: no new stored data; a per-run set of mixed session ids, pruned when the id disappears.
- Security and privacy: unchanged; no command line is read into logs or messages.
- UI states: N/A: no screen; alert text unchanged.
- Limits: at most 5000 files stat'ed per alert by at most 16 threads (64 alive across alerts), 2 s deadline.

Flow: not needed: three local fixes inside the existing loop, each covered by a unit test.

## Out of scope
- The accepted limits of the parent intent (short-lived processes, ASLR off).

## Open questions
None.
