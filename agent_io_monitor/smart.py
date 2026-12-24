"""The drive's wear from SMART (AIM-28): `smartctl -j -H -A <drive>`, read-only, never a serial number.

On Linux smartctl usually needs root to open an NVMe drive; then `sudo -n -k` is tried once, which never asks for a
password, ignores a cached ticket and works only when the owner has allowed exactly that command in sudoers (doctor
prints the line). Both are tried, and the line offered, only for a permission error, a smartctl that only root can
change (owned by root, as is every folder above it, none writable by group or others) and a plain device path: a
line naming a binary the user can replace would hand out root.
"""
from __future__ import annotations

import json
import os
import plistlib
import pwd
import re
import stat as stat_mod
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from agent_io_monitor import hints

UNIT = 512_000  # an NVMe data unit: 1,000 blocks of 512 bytes
TIMEOUT = 10
SUDO = "/usr/bin/sudo"
DISKUTIL = "/usr/sbin/diskutil"
DIRS = ("/opt/homebrew/bin", "/usr/local/bin", "/usr/sbin", "/usr/local/sbin", "/sbin")  # launchd's PATH lacks the first
DISK_NAME = re.compile(r"nvme\d+n\d+|sd[a-z]+|vd[a-z]+|mmcblk\d+")
INSTALL = "install smartmontools (macOS: brew install smartmontools; Ubuntu: sudo apt install smartmontools)"
SUDO_DEVICE = re.compile(r"/dev/[A-Za-z0-9_./-]+")  # nothing sudoers reads as special (, : = \\ * ? [ ] space)
PLAIN_PATH = re.compile(r"/[A-Za-z0-9_./-]+")
USER_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")  # logins such as 0xname start with a digit
SUDO_ALIAS = re.compile(r"[A-Z][A-Z0-9_]*")  # sudoers reads such a name (ALL, BOB) as an alias, not a user
MAX_UNITS = 2 ** 128  # the NVMe counter is 128 bits; more is not a reading
DENIED = ("Permission denied", "Operation not permitted")


@dataclass(frozen=True)
class Reading:
    device: str
    passed: bool | None
    written: int | None = None  # bytes, from data units written
    used_pct: int | None = None  # the drive's own estimate of its rated life used; may pass 100
    spare_pct: int | None = None
    spare_min_pct: int | None = None
    critical: int | None = None

    def problems(self) -> list[str]:
        """What the drive itself flags (owner 2026-12-23: no threshold of our own)."""
        out = []
        if self.critical:
            out.append(f"critical warning 0x{self.critical:02x}")
        if self.spare_pct is not None and self.spare_min_pct is not None and self.spare_pct < self.spare_min_pct:
            out.append(f"available spare {self.spare_pct}% is below the drive's threshold of {self.spare_min_pct}%")
        if self.passed is False:
            out.append("health check failed")
        return out


@dataclass(frozen=True)
class Unreadable:
    why: str
    fix: str | None = None
    open_failed: bool = False  # the drive could not be opened (exit bit 1), or no data for a permission error
    answered: bool = False  # smartctl itself ran and said why, as against a refused sudo
    timed_out: bool = False


def _count(v) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) and 0 <= v < MAX_UNITS else None


def _reason(meta) -> str | None:
    """smartctl's own message, a permission error first (a warning can come ahead of it)."""
    msgs = meta.get("messages")
    texts = [str(m["string"]) for m in msgs if isinstance(m, dict) and m.get("string")] if isinstance(msgs, list) else []
    return next((t for t in texts if any(d in t for d in DENIED)), texts[0] if texts else None)


def parse(text, device: str) -> Reading | Unreadable:
    try:
        d = json.loads(text)
    except (TypeError, ValueError):
        return Unreadable("smartctl gave no JSON")
    if not isinstance(d, dict):
        return Unreadable("smartctl gave no JSON")
    meta = d.get("smartctl") if isinstance(d.get("smartctl"), dict) else {}
    status = meta.get("exit_status")
    status = status if isinstance(status, int) else 0
    if status & 3:  # bit 0: command line or device type; bit 1: the drive could not be opened
        return Unreadable(_reason(meta) or f"smartctl exit {status}", open_failed=bool(status & 2), answered=True)
    health = d.get("smart_status")
    passed = health.get("passed") if isinstance(health, dict) else None
    passed = passed if isinstance(passed, bool) else None
    log = d.get("nvme_smart_health_information_log")
    if not isinstance(log, dict):
        if passed is None:  # opened but its SMART data refused (a user in group disk) gives exit 4: root may help
            why = _reason(meta)
            return Unreadable(why or "no SMART data in smartctl's answer", answered=True,
                              open_failed=bool(why) and any(d in why for d in DENIED))
        return Reading(device, passed)
    units = _count(log.get("data_units_written"))
    return Reading(device, passed, written=units * UNIT if units is not None else None,
                   used_pct=_count(log.get("percentage_used")), spare_pct=_count(log.get("available_spare")),
                   spare_min_pct=_count(log.get("available_spare_threshold")),
                   critical=_count(log.get("critical_warning")))


def summary(r: Reading, tbw: float | None) -> str:
    parts = []
    if r.written is not None:
        tb = r.written / 1e12
        s = f"{tb:.1f} TB written so far" if tb >= 1 else f"{r.written / 1e9:.0f} GB written so far"
        if tbw:
            s += f" ({100 * tb / tbw:.1f}% of the {tbw:g} TBW rating)"
        parts.append(s)
    if r.used_pct is not None:
        parts.append(f"{r.used_pct}% of its rated life used")
    if r.spare_pct is not None:
        parts.append(f"spare {r.spare_pct}%")
    if not parts:
        verdict = {True: "passed", False: "failed", None: "unknown"}[r.passed]
        parts.append(f"health check {verdict} (wear figures are read from NVMe drives only)")
    text = ", ".join(parts)
    problems = r.problems()
    if problems and parts[0].startswith("health check"):
        problems = [p for p in problems if p != "health check failed"]  # already said
    return text + (f"; the drive reports: {', '.join(problems)}" if problems else "")


def find_smartctl(which=shutil.which, is_exe=None) -> str | None:
    found = which("smartctl")
    if found:
        return found
    is_exe = is_exe or (lambda p: os.path.isfile(p) and os.access(p, os.X_OK))
    for d in DIRS:
        p = f"{d}/smartctl"
        if is_exe(p):
            return p
    return None


def linux_device(home: Path, sys_root="/sys", stat=os.stat) -> str | None:
    """The whole disk behind the file system that holds `home`, or None."""
    try:
        dev = stat(home).st_dev
    except OSError:
        return None
    if os.major(dev) == 0:  # btrfs, tmpfs, overlay: no block device to follow
        return None
    node = Path(os.path.realpath(Path(sys_root) / "dev" / "block" / f"{os.major(dev)}:{os.minor(dev)}"))
    for _ in range(4):
        if not node.is_dir():
            return None
        if (node / "partition").exists():
            node = node.parent
        elif node.name.startswith("dm-"):
            try:
                slaves = list((node / "slaves").iterdir())
            except OSError:
                return None
            if len(slaves) != 1:
                return None
            node = Path(os.path.realpath(slaves[0]))
        else:
            break
    return f"/dev/{node.name}" if DISK_NAME.fullmatch(node.name) else None


def mac_device(run=None) -> str | None:
    """The physical disk of the APFS container that holds `/` (`disk0s2` → `disk0`), or None."""
    run = run or bounded_run
    try:
        r = run([DISKUTIL, "info", "-plist", "/"], capture_output=True, timeout=TIMEOUT)
        if r.returncode != 0:
            return None
        info = plistlib.loads(r.stdout)
    except (OSError, subprocess.SubprocessError, ValueError, plistlib.InvalidFileException):
        return None
    if not isinstance(info, dict):
        return None
    name = None
    stores = info.get("APFSPhysicalStores")
    if isinstance(stores, list) and stores and isinstance(stores[0], dict):
        name = stores[0].get("APFSPhysicalStore")
    name = name or info.get("ParentWholeDisk")
    m = re.match(r"disk\d+", name) if isinstance(name, str) else None
    return m.group(0) if m else None


def bounded_run(args, capture_output=True, text=False, timeout=TIMEOUT, **_):
    """subprocess.run that returns within `timeout` even when the child cannot be killed (one run by sudo has real
    uid 0, so kill() fails with EPERM and subprocess.run would wait for it without limit): raises TimeoutExpired."""
    p = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=text)
    try:
        out, _ = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            p.kill()
        except OSError:
            pass
        try:
            p.stdout.close()
        except OSError:
            pass
        raise  # not waited for: Popen reaps it later, when it has exited
    return subprocess.CompletedProcess(args, p.returncode, out, "")


def root_only(path: str, stat=os.stat, realpath=os.path.realpath) -> bool:
    """Whether only root can change what `path` resolves to: it and every folder above it owned by root, none group-
    or other-writable (a folder with the sticky bit, such as /tmp, still counts as writable). Callers must name the
    resolved path wherever they use it, since a symlink in a user's folder can be repointed."""
    p = Path(realpath(path))
    for node in (p, *p.parents):
        try:
            st = stat(node)
        except OSError:
            return False
        if st.st_uid != 0 or st.st_mode & (stat_mod.S_IWGRP | stat_mod.S_IWOTH):
            return False
    return True


def user_name(getpwuid=pwd.getpwuid, uid=None) -> str:
    try:
        name = getpwuid(os.getuid() if uid is None else uid).pw_name
    except (KeyError, OSError):
        return "<user>"
    return name if USER_NAME.fullmatch(name) and not SUDO_ALIAS.fullmatch(name) else "<user>"


def _home(home) -> Path | None:
    try:
        return Path(home) if home is not None else Path.home()
    except (RuntimeError, KeyError):
        return None


def read(env=None, home=None, platform=None, run=bounded_run, which=shutil.which, is_exe=None, sys_root="/sys",
         stat=os.stat, user=None, owned_by_root=None) -> Reading | Unreadable:
    env = os.environ if env is None else env
    mac = (sys.platform if platform is None else platform) == "darwin"
    smartctl = find_smartctl(which, is_exe)
    if not smartctl:
        return Unreadable("smartctl not found", INSTALL)
    device = (env.get("AIM_SMART_DEVICE") or "").strip()
    if device.startswith("-"):
        return Unreadable(f"AIM_SMART_DEVICE {device!r} is not a device", "set it to a drive such as /dev/nvme0n1")
    if not device:
        h = _home(home)
        device = (mac_device(run) if mac else linux_device(h, sys_root, stat) if h is not None else None) or ""
    if not device:
        return Unreadable("cannot tell which drive holds the home folder",
                          "set AIM_SMART_DEVICE (for example /dev/nvme0n1, or disk0 on macOS)")
    args = [smartctl, "-j", "-H", "-A", device]
    first = _run(run, args, device)
    if mac or not (isinstance(first, Unreadable) and first.open_failed and any(d in first.why for d in DENIED)):
        return first  # root helps only with a permission error, and macOS needs none for its own SSD
    only_root = owned_by_root or root_only
    if not SUDO_DEVICE.fullmatch(device) or ".." in device.split("/"):
        return Unreadable(first.why, "set AIM_SMART_DEVICE to the drive's plain path, such as /dev/nvme0n1, "
                                     "for a sudoers line")
    if not only_root(os.path.dirname(device)):  # /dev/shm and the like: a user could put a file there
        return Unreadable(first.why, f"{os.path.dirname(device)} can be changed by a user other than root, so no "
                                     "sudoers line is offered for a drive there")
    real = os.path.realpath(smartctl)  # checked and named as resolved: a user's symlink could be repointed
    if not os.path.isabs(smartctl) or not PLAIN_PATH.fullmatch(real) or not only_root(real):  # relative: by cwd
        return Unreadable(first.why, f"{real} can be changed by a user other than root, so no sudoers line is "
                                     "offered for it: use the system's smartctl (sudo apt install smartmontools)")
    sudo_args = [real, *args[1:]]
    # -n: never ask for a password; -k: ignore a cached sudo ticket, so only the sudoers line lets it through, as for
    # the service (a ticket left by `sudo apt install` in doctor's terminal would hide that the line is missing)
    second = _run(run, [SUDO, "-n", "-k", *sudo_args], device)
    if isinstance(second, Reading):
        return second
    if second.answered:  # sudo let it run (the line is there): smartctl's own reason as root, no line to add
        return Unreadable(f"as root: {second.why}")
    why = f"{first.why}; {second.why}" if second.timed_out else first.why  # sudo may stall before it checks the line
    who = user or user_name()
    return Unreadable(why, f"to let the monitor read it without a password, add with "
                                 f"`sudo visudo -f /etc/sudoers.d/agent-io-monitor` the line "
                                 f"`{who} ALL=(root) NOPASSWD: {' '.join(sudo_args)}`")


def _run(run, args, device) -> Reading | Unreadable:
    try:
        r = run(args, capture_output=True, text=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        return Unreadable(f"{os.path.basename(args[0])} did not answer within {TIMEOUT} s", timed_out=True)
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        return Unreadable(f"cannot run {os.path.basename(args[0])} ({type(e).__name__})")
    return parse(r.stdout, device)


def _safe_read(read_fn, kw) -> Reading | Unreadable:
    try:
        return read_fn(**kw)
    except Exception as e:  # a bug here must never cost an alert, a report or doctor
        return Unreadable(f"SMART not read ({type(e).__name__})")


def alert_line(env=None, read_fn=read, **kw) -> str | None:
    env = os.environ if env is None else env
    r = _safe_read(read_fn, dict(kw, env=env))
    return f"Drive (SMART): {summary(r, hints.tbw_from(env))}." if isinstance(r, Reading) else None


def report_line(env=None, read_fn=read, **kw) -> str:
    env = os.environ if env is None else env
    r = _safe_read(read_fn, dict(kw, env=env))
    return f"drive now: {summary(r, hints.tbw_from(env))}" if isinstance(r, Reading) else f"drive now: not read ({r.why})"


def doctor_row(env=None, read_fn=read, **kw) -> tuple[str, str, str]:
    """OK with the figures; WARN when the drive flags a problem or cannot be read. Never FAIL."""
    env = os.environ if env is None else env
    r = _safe_read(read_fn, dict(kw, env=env))
    if isinstance(r, Unreadable):
        return "WARN", "drive", r.why + (f": {r.fix}" if r.fix else "")
    return ("WARN" if r.problems() else "OK"), "drive", f"{r.device}: {summary(r, hints.tbw_from(env))}"
