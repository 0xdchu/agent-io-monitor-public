"""CLI: run (the service loop), once (measure by hand), report (a day's totals), test-alert, doctor (check the setup)."""
from __future__ import annotations

import argparse
import os
import shutil
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

from agent_io_monitor import darwin, notify, procfs, smart
from agent_io_monitor.attribution import Tracker
from agent_io_monitor.notify import human
from agent_io_monitor.rules import DAILY_LIMIT, THRESHOLD_BPH, local_day
from agent_io_monitor.service import Monitor, log
from agent_io_monitor.store import Store, default_dir, state_dir

INTERVAL_S = 60


def agents(env=None) -> tuple[str, ...]:
    raw = (os.environ if env is None else env).get("AIM_AGENTS")
    return tuple(a.strip() for a in raw.split(",") if a.strip()) if raw else procfs.DEFAULT_AGENTS


def on_mac(platform=None) -> bool:
    return (sys.platform if platform is None else platform) == "darwin"


def snapshot():
    return darwin.snapshot(agents()) if on_mac() else procfs.snapshot("/proc", agents())


def disk_written_bytes() -> int | None:
    return darwin.disk_written_bytes() if on_mac() else procfs.disk_written_bytes()


def steady_clock() -> float:
    """A clock that counts time spent in suspend (like the wall clock) but ignores clock changes: CLOCK_BOOTTIME
    on Linux; on macOS CLOCK_MONOTONIC, which there keeps counting while the Mac sleeps (CLOCK_BOOTTIME does not
    exist on macOS)."""
    return time.clock_gettime(time.CLOCK_MONOTONIC if on_mac() else time.CLOCK_BOOTTIME)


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
    if on_mac():
        m = Monitor(Store(state_dir()), snapshot_fn=snapshot, disk_fn=darwin.disk_written_bytes,
                    files_fn=darwin.writable_files, rank_fn=darwin.rank_files, boot_fn=darwin.boot_id,
                    last_pid_fn=darwin.last_pid, recheck_fn=darwin.still_holds, ticks_fn=darwin.now_ticks,
                    drive_fn=smart.alert_line)
    else:
        m = Monitor(Store(state_dir()), snapshot_fn=snapshot, last_pid_fn=procfs.last_pid,
                    recheck_fn=procfs.still_holds, ticks_fn=procfs.boot_ticks, drive_fn=smart.alert_line)
    log(f"started; agents {','.join(agents())}; state {state_dir()}")
    try:
        with open("/proc/sys/kernel/randomize_va_space") as f:
            aslr = f.read().strip()
        if aslr == "0":
            log("warning: ASLR is off (kernel.randomize_va_space=0): an exec from a non-main thread can be "
                "counted twice")
    except OSError:
        pass
    global _stopping
    _stopping = False
    signal.signal(signal.SIGTERM, _stop)  # systemctl stop and restart: end the loop, then save (AIM-10)
    signal.signal(signal.SIGINT, _stop)
    try:
        run_loop(m, args.interval)
    finally:
        # After any exit, a later signal must not cut the save short (AIM-11, AIM-12). Known window: after a non-signal
        # exit (an exception from run_loop), a first signal whose handler runs before this statement still raises.
        _stopping = True
        m.save_on_stop()


_stopping = False  # set by the first stop signal and by the exit of cmd_run's loop (AIM-12)


def _stop(signum, frame) -> None:
    """The one handler for SIGTERM and SIGINT. The first call ends the loop; any later call returns, so the save
    that follows is not cut short (AIM-11, AIM-12). No signal.signal() here: CPython runs pending handlers inside it."""
    global _stopping
    if _stopping:
        return
    _stopping = True
    if signum == signal.SIGINT:
        raise KeyboardInterrupt  # as Python's default handler does
    raise SystemExit(0)  # systemd counts a clean stop only on exit 0


def cmd_once(args) -> int:
    t = Tracker()
    t.update(snapshot())
    disk0 = disk_written_bytes()
    time.sleep(args.seconds)
    deltas = t.update(snapshot())
    disk1 = disk_written_bytes()
    disk = disk1 - disk0 if disk0 is not None and disk1 is not None else 0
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
    print(f"  {smart.report_line()}")
    return 0


def cmd_test_alert(args) -> int:
    text = (f"✅ agent-io-monitor is running: it alerts when an agent writes ≥ {THRESHOLD_BPH / 1e9:g} GB/h to disk "
            f"for 15 minutes, or when agents write ≥ {DAILY_LIMIT / 1e9:g} GB in one day.")
    drive = smart.alert_line()
    if drive:
        text += "\n" + drive
    ok, err = notify.send(text)
    row = {"t": int(time.time()), "rule": "test", "agent": None, "pid": None, "rate_gbh": 0, "bytes": 0,
           "sent": ok, "error": err}
    try:
        Store(state_dir()).append_alert(row)
    except OSError as e:
        log(f"cannot write alert: {e}")
    print("sent" if ok else f"not sent: {err}")
    return 0 if ok else 1


def shown(text):
    """`text` with every character a terminal would not print as itself escaped (control characters, line
    separators, and the surrogates that stand for bytes that are not UTF-8 in a file name), so a row stays one line
    and printing it never fails."""
    return "".join("\\\\" if c == "\\" else c if c.isprintable() else repr(c)[1:-1] for c in text)


def doctor(*, proc_root="/proc", env=None, home=None, which=shutil.which, run=subprocess.run,
           snapshot_fn=None, platform=None, counters_fn=None, uid=None) -> list[tuple[str, str, str]]:
    """One (level, check, detail) row per setup check; level is OK, WARN or FAIL. Sends no message (on Linux a refused
    sudo for the drive row may mail root), never runs the sender, writes only a probe file (removed) in the state
    folder, and puts no pid, cwd or command line in a row.
    platform: sys.platform by default; on macOS the counters, service and agents rows use the darwin backend and
    launchd, and there is no ASLR row (an exec keeps the counter there)."""
    env = os.environ if env is None else env
    root = Path(proc_root)
    rows: list[tuple[str, str, str]] = []
    mac = on_mac(platform)

    if mac:
        ok, detail = (counters_fn or darwin.counters_readable)()
        rows.append(("OK" if ok else "FAIL", "write counters", detail))
    else:
        rows += _linux_counter_rows(root)
    rows += _common_rows(env, home, which)
    rows.append(_launchd_row(run, uid) if mac else _systemd_row(run))

    try:
        snap = (snapshot_fn or (lambda: darwin.snapshot(agents(env)) if mac else
                                procfs.snapshot(proc_root, agents(env))))()
        counts: dict[str, int] = {}
        for p in snap.values():
            if p.agent:
                counts[p.agent] = counts.get(p.agent, 0) + 1
        rows.append(("OK", "agents", ", ".join(f"{a} ×{n}" for a, n in sorted(counts.items())) or "none running"))
    except Exception as e:
        rows.append(("WARN", "agents", f"cannot list processes ({type(e).__name__})"))
    rows.append(smart.doctor_row(env=env, home=home, platform=platform))  # never FAIL (AIM-28)
    return [(level, name, shown(detail)) for level, name, detail in rows]  # each row one printable line


def _launchd_row(run, uid=None) -> tuple[str, str, str]:
    target = f"gui/{os.getuid() if uid is None else uid}/{darwin.LAUNCHD_LABEL}"
    try:
        r = run(["launchctl", "print", target], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return ("WARN", "service", "launchctl not reachable")
    if r.returncode != 0:
        return ("WARN", "service", f"{darwin.LAUNCHD_LABEL} is not loaded (./install-macos.sh)")
    state = next((line.split("=", 1)[1].strip() for line in (r.stdout or "").splitlines()
                  if line.strip().startswith("state =")), "")
    if state == "running":
        return ("OK", "service", "running (launchd)")
    return ("WARN", "service", f"{darwin.LAUNCHD_LABEL} is {state or 'in an unknown state'} "
            f"(launchctl kickstart -k {target})")


def _linux_counter_rows(root: Path) -> list[tuple[str, str, str]]:
    rows: list[tuple[str, str, str]] = []
    try:
        with open(root / "thread-self" / "io") as f:
            ok = any(line.startswith("write_bytes:") for line in f)
        rows.append(("OK", "write counters", "write_bytes is readable") if ok else
                    ("FAIL", "write counters", f"no write_bytes line in {root}/thread-self/io: Linux /proc is needed"))
    except OSError as e:
        rows.append(("FAIL", "write counters", f"cannot read {root}/thread-self/io ({type(e).__name__}): "
                     "Linux /proc is needed"))

    try:
        with open(root / "sys" / "kernel" / "randomize_va_space") as f:
            aslr = f.read().strip()
        if aslr in ("1", "2"):
            rows.append(("OK", "ASLR", f"randomize_va_space={aslr}"))
        else:
            rows.append(("WARN", "ASLR", f"randomize_va_space={aslr or 'empty'}: an exec from a non-main thread "
                         "can be counted twice"))
    except OSError as e:
        rows.append(("WARN", "ASLR", f"cannot read {root}/sys/kernel/randomize_va_space ({type(e).__name__})"))
    return rows


def _common_rows(env, home, which) -> list[tuple[str, str, str]]:
    rows: list[tuple[str, str, str]] = []
    try:
        home_dir = Path.home() if home is None else Path(home)
    except (RuntimeError, KeyError):  # HOME unset and no password entry
        home_dir = None
    folder = Path(env["AIM_STATE"]) if env.get("AIM_STATE") else (
        default_dir(home_dir) if home_dir is not None else None)  # the service's own default, never a copy
    if folder is None:
        rows.append(("FAIL", "state folder", "home folder unknown: set HOME or AIM_STATE"))
    else:
        try:
            folder.mkdir(parents=True, exist_ok=True)
            probe = folder / ".doctor-probe"
            probe.write_text("ok")
            probe.unlink()
            rows.append(("OK", "state folder", f"{folder} is writable"))
        except OSError as e:
            rows.append(("FAIL", "state folder", f"{folder} is not writable ({type(e).__name__}: {e.strerror or e})"))

    sender, why = notify.resolve_sender(env=env, home=home, which=which)  # no home folder: no cos-tg-send step
    path = sender if sender is None or "/" in sender else which(sender)  # a bare name runs from the PATH, as a send
    if sender is None:
        rows.append(("FAIL", "sender", f"{why}: set AIM_SEND (README, Senders)"))
    elif path is None:
        rows.append(("FAIL", "sender", f"{sender} ({why}) is not found on the PATH"))
    elif not os.path.isfile(path):
        rows.append(("FAIL", "sender", f"{path} ({why}) does not exist or is not a file"))
    elif not os.access(path, os.X_OK):
        rows.append(("FAIL", "sender", f"{path} ({why}) is not executable"))
    else:
        rows.append(("OK", "sender", f"{path} ({why})"))

    cfg = home_dir / ".config" / "agent-io-monitor" if home_dir is not None else None

    def is_open(entry):  # a regular *.env file, or a link to one, with any permission bit for group or others
        if not entry.name.endswith(".env"):
            return False
        try:
            st = entry.stat()  # follows a link, as the senders do
        except OSError:  # a dangling link: nothing to read
            return False
        return stat.S_ISREG(st.st_mode) and bool(st.st_mode & 0o077)

    if cfg is None:
        open_files = None
        rows.append(("WARN", "config files", "home folder unknown: config files not checked"))
    else:
        try:
            with os.scandir(cfg) as it:  # unlike Path.glob, raises when the folder cannot be listed
                open_files = sorted(e.path for e in it if is_open(e))
        except FileNotFoundError:
            open_files = []
        except OSError as e:
            open_files = None
            rows.append(("WARN", "config files", f"cannot list {cfg} ({type(e).__name__})"))
    if open_files:
        rows.append(("WARN", "config files", f"open to group or others (secrets): {', '.join(open_files)}: "
                     "chmod 600 each"))
    elif open_files is not None:
        rows.append(("OK", "config files", f"no *.env in {cfg} is open to group or others"))
    return rows


def _systemd_row(run) -> tuple[str, str, str]:
    rows: list[tuple[str, str, str]] = []
    try:
        r = run(["systemctl", "--user", "is-active", "agent-io-monitor"], capture_output=True, text=True, timeout=5)
        state = (r.stdout or "").strip()
        said = (r.stderr or "").strip().splitlines()
        if state == "active":
            rows.append(("OK", "service", "active"))
        elif state:
            rows.append(("WARN", "service", f"agent-io-monitor is {state} (systemctl --user start agent-io-monitor)"))
        else:  # systemd itself did not answer (no user bus): its reason is on stderr
            rows.append(("WARN", "service", f"systemd did not answer: {said[-1] if said else f'exit {r.returncode}'}"))
    except (OSError, subprocess.SubprocessError):
        rows.append(("WARN", "service", "systemd not reachable"))
    return rows[0]


def cmd_doctor(args) -> int:
    rows = doctor()
    for level, check, detail in rows:
        print(f"{level:<4} {check}: {detail}")
    return 1 if any(r[0] == "FAIL" for r in rows) else 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python3 -m agent_io_monitor", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="sample every interval, log, alert (the service)")
    r.add_argument("--interval", type=int, default=INTERVAL_S)
    o = sub.add_parser("once", help="measure for some seconds and print a table")
    o.add_argument("--seconds", type=int, default=10)
    rp = sub.add_parser("report", help="per-agent totals for one day")
    rp.add_argument("day", nargs="?", default=local_day(time.time()), help="YYYY-MM-DD, today by default")
    sub.add_parser("test-alert", help="send one test message through the sender (see doctor for which one)")
    sub.add_parser("doctor", help="check the setup: counters, ASLR (Linux), state folder, sender, config files, service, agents, "
                                  "drive (SMART); "
                                  "sends no message")
    args = p.parse_args(argv)
    if args.cmd == "report":
        try:
            time.strptime(args.day, "%Y-%m-%d")
        except ValueError:
            p.error(f"day must be YYYY-MM-DD, got {args.day!r}")
    if getattr(args, "seconds", 1) < 1 or getattr(args, "interval", 1) < 1:
        p.error("seconds and interval must be at least 1")
    return {"run": cmd_run, "once": cmd_once, "report": cmd_report, "test-alert": cmd_test_alert,
            "doctor": cmd_doctor}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
