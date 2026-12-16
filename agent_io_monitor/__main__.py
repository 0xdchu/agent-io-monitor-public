"""CLI: run (the service loop), once (measure by hand), report (a day's totals), test-alert."""
from __future__ import annotations

import argparse
import os
import signal
import sys
import time

from agent_io_monitor import notify, procfs
from agent_io_monitor.attribution import Tracker
from agent_io_monitor.notify import human
from agent_io_monitor.rules import DAILY_LIMIT, THRESHOLD_BPH, local_day
from agent_io_monitor.service import Monitor, log
from agent_io_monitor.store import Store, state_dir

INTERVAL_S = 60


def agents() -> tuple[str, ...]:
    env = os.environ.get("AIM_AGENTS")
    return tuple(a.strip() for a in env.split(",") if a.strip()) if env else procfs.DEFAULT_AGENTS


def snapshot():
    return procfs.snapshot("/proc", agents())


def steady_clock() -> float:
    """CLOCK_BOOTTIME: counts time spent in suspend (like the wall clock) but ignores clock changes."""
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def run_loop(m: Monitor, interval: float, wall=time.time, clock=steady_clock, sleep=time.sleep,
             tick=time.monotonic) -> None:
    next_t = tick()
    while True:
        try:
            m.step(wall(), clock())
        except Exception as e:  # keep sampling whatever one step hit
            log(f"step failed: {type(e).__name__}: {e}")
        next_t += interval
        now = tick()
        if next_t < now:  # a slow step (a hung send): skip the missed ticks instead of catching up in a burst
            next_t = now + interval
        sleep(next_t - now)


def cmd_run(args) -> int:
    m = Monitor(Store(state_dir()), snapshot_fn=snapshot, last_pid_fn=procfs.last_pid,
                recheck_fn=procfs.still_holds, ticks_fn=procfs.boot_ticks)
    log(f"started; agents {','.join(agents())}; state {state_dir()}")
    try:
        with open("/proc/sys/kernel/randomize_va_space") as f:
            aslr = f.read().strip()
        if aslr == "0":
            log("warning: ASLR is off (kernel.randomize_va_space=0): an exec from a non-main thread can be "
                "counted twice")
    except OSError:
        pass
    signal.signal(signal.SIGTERM, _stop)  # systemctl stop and restart: end the loop, then save (AIM-10)
    try:
        run_loop(m, args.interval)
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)  # also after any other exit (Ctrl-C): no SIGTERM during the save
        m.save_on_stop()


def _stop(signum, frame) -> None:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)  # its first line: a second SIGTERM must not skip the save (AIM-11)
    raise SystemExit(0)


def cmd_once(args) -> int:
    t = Tracker()
    t.update(snapshot())
    disk0 = procfs.disk_written_bytes()
    time.sleep(args.seconds)
    deltas = t.update(snapshot())
    disk = procfs.disk_written_bytes() - disk0
    print(f"{'agent':<14}{'pid':>9}  {'self':>9}  {'children':>9}  {'MB/h':>9}  cwd")
    rows = sorted(deltas.items(), key=lambda kv: -kv[1].total)
    for k, d in rows:
        info = t.session_info(k)
        rate = d.total * 3600 / args.seconds / 1e6
        print(f"{k[0]:<14}{k[1]:>9}  {human(d.self_bytes):>9}  {human(d.children_bytes):>9}  {rate:>9.0f}  "
              f"{info.cwd if info else '?'}")
    if not rows:
        print("(no agent running)")
    total = sum(d.total for d in deltas.values())
    print(f"\n{args.seconds}s: agents {human(total)}, whole disk {human(disk)}")
    return 0


def cmd_report(args) -> int:
    rep = Store(state_dir()).report(args.day)
    if rep is None:
        print(f"no data for {args.day}")
        return 1
    total = sum(rep["agents"].values())
    hours = (rep["last"] - rep["first"]) / 3600
    print(f"{rep['day']}: {rep['samples']} samples over {hours:.1f} h")
    for agent, b in sorted(rep["agents"].items(), key=lambda kv: -kv[1]):
        print(f"  {agent:<14}{human(b):>10}")
    share = f"{100 * total / rep['disk']:.1f}%" if rep["disk"] else "n/a"
    print(f"  {'all agents':<14}{human(total):>10}  of {human(rep['disk'])} written to disk ({share})")
    return 0


def cmd_test_alert(args) -> int:
    text = (f"✅ agent-io-monitor đang chạy: sẽ báo khi một agent ghi ổ đĩa ≥ {THRESHOLD_BPH / 1e9:g} GB/h "
            f"trong 15 phút, hoặc các agent ghi ≥ {DAILY_LIMIT / 1e9:g} GB trong một ngày.")
    ok, err = notify.send(text)
    row = {"t": int(time.time()), "rule": "test", "agent": None, "pid": None, "rate_gbh": 0, "bytes": 0,
           "sent": ok, "error": err}
    try:
        Store(state_dir()).append_alert(row)
    except OSError as e:
        log(f"cannot write alert: {e}")
    print("sent" if ok else f"not sent: {err}")
    return 0 if ok else 1


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python3 -m agent_io_monitor", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="sample every interval, log, alert (the service)")
    r.add_argument("--interval", type=int, default=INTERVAL_S)
    o = sub.add_parser("once", help="measure for some seconds and print a table")
    o.add_argument("--seconds", type=int, default=10)
    rp = sub.add_parser("report", help="per-agent totals for one day")
    rp.add_argument("day", nargs="?", default=local_day(time.time()), help="YYYY-MM-DD, today by default")
    sub.add_parser("test-alert", help="send one test message to Telegram")
    args = p.parse_args(argv)
    if args.cmd == "report":
        try:
            time.strptime(args.day, "%Y-%m-%d")
        except ValueError:
            p.error(f"day must be YYYY-MM-DD, got {args.day!r}")
    if getattr(args, "seconds", 1) < 1 or getattr(args, "interval", 1) < 1:
        p.error("seconds and interval must be at least 1")
    return {"run": cmd_run, "once": cmd_once, "report": cmd_report, "test-alert": cmd_test_alert}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
