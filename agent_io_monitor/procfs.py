"""Read per-thread write counters from /proc and disk counters from /sys. Read-only; never keeps command lines.

Only per-thread counters (`/proc/<pid>/task/<tid>/io`) are used: unlike `/proc/<pid>/io` they never
include the lifetime writes of reaped children or exited threads, so nothing can be counted twice.
"""
from __future__ import annotations

import errno
import os
import time
from dataclasses import dataclass
from pathlib import Path

DEFAULT_AGENTS = ("claude", "codex", "agy", "antigravity", "gemini", "opencode", "cursor-agent", "hermes",
                  "omlx-server")  # omlx-server: an MLX LLM server with an SSD prompt cache (AIM-28, owner 2026-12-23)
INTERPRETERS = ("node", "bun", "deno", "python", "python3")
SKIP_DISKS = ("loop", "ram", "zram", "dm-", "md", "sr", "fd")


@dataclass(frozen=True)
class Proc:
    pid: int
    ppid: int
    start: int  # clock ticks after boot; (pid, start) names one process across pid reuse
    comm: str
    cwd: str
    agent: str | None
    threads: tuple = ()  # ((tid, write_bytes or None when the kernel hides it), ...)
    pgid: int = 0
    sid: int = 0
    image: tuple = ()  # (startcode, startstack): changes on every exec (stack placement is randomized)


def parse_stat(text: str) -> tuple[int, int, str]:
    """(ppid, start, comm) from /proc/<pid>/stat; comm may hold spaces and parentheses."""
    ppid, start, comm, _ = parse_stat_state(text)
    return ppid, start, comm


def parse_stat_state(text: str) -> tuple[int, int, str, str]:
    head, _, tail = text.rpartition(")")
    comm = head.split("(", 1)[1]
    fields = tail.split()
    return int(fields[1]), int(fields[19]), comm, fields[0]


def parse_stat_ids(text: str) -> tuple[int, int, tuple]:
    """(pgid, sid, image) from /proc/<pid>/stat; image is () when the kernel hides the addresses."""
    fields = text.rpartition(")")[2].split()
    image = (int(fields[23]), int(fields[25])) if len(fields) > 25 else ()
    # the kernel masks the addresses of a process whose counters it hides (startcode 1, startstack 0)
    return int(fields[2]), int(fields[3]), image if image and image[1] else ()


def parse_io(text: str) -> int:
    for line in text.splitlines():
        if line.startswith("write_bytes:"):
            return int(line.split(":", 1)[1])
    raise ValueError("no write_bytes")


def _base(path: str) -> str:
    name = os.path.basename(path)
    return name[:-4] if name.endswith(".exe") else name


def match_agent(comm: str, argv: list[str], agents) -> str | None:
    names = set(agents)
    candidates = [_base(comm)]
    if argv:
        candidates.append(_base(argv[0]))
        if len(argv) > 1 and (_base(argv[0]) in INTERPRETERS or _base(argv[0]).startswith("python")):
            candidates.append(_base(argv[1]))
    for c in candidates:
        if c in names:
            return c
    return None


GONE = (errno.ENOENT, errno.ESRCH)
HIDDEN = (errno.EACCES, errno.EPERM)


class SnapshotError(OSError):
    """A read failed for a reason other than the process being gone or hidden (EMFILE, ENOMEM, EIO):
    the snapshot would be incomplete, so the caller skips this sample instead of dropping members."""


def _gone(e: OSError) -> bool:
    return e.errno in GONE


def _read(path: Path) -> str:
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def _threads(pdir: Path) -> tuple:
    out = []
    try:
        tids = os.listdir(pdir / "task")
    except OSError as e:
        if _gone(e):
            return ()
        raise SnapshotError(e.errno, f"task list: {e}") from e
    for tid in tids:
        if not tid.isdigit():
            continue
        try:
            out.append((int(tid), parse_io(_read(pdir / "task" / tid / "io"))))
        except ValueError:
            out.append((int(tid), None))
        except OSError as e:
            if e.errno in HIDDEN:
                out.append((int(tid), None))  # alive but hidden (zombie, non-dumpable, another user's)
            elif not _gone(e):
                raise SnapshotError(e.errno, f"thread io: {e}") from e
    return tuple(sorted(out))


def clean(text: str) -> str:
    """A path or name as valid UTF-8 (undecodable bytes become U+FFFD), safe to log and send."""
    return text.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def _readlink(path: Path) -> str:
    try:
        return clean(os.readlink(path))
    except OSError:
        return "?"


def read_proc(pid: int, root: Path, agents) -> Proc | None:
    pdir = root / str(pid)
    try:
        stat = _read(pdir / "stat")
    except OSError as e:
        if _gone(e):
            return None
        raise SnapshotError(e.errno, f"stat: {e}") from e
    try:
        ppid, start, comm, _state = parse_stat_state(stat)
        pgid, sid, image = parse_stat_ids(stat)
    except (ValueError, IndexError):
        return None  # torn read of a process going away
    comm = clean(comm)
    try:
        with open(pdir / "cmdline", "rb") as f:
            argv = [a.decode("utf-8", "replace") for a in f.read().split(b"\0") if a]
    except OSError:
        argv = []  # hidden (another user's, non-dumpable, zombie): match by name only
    agent = match_agent(comm, argv, agents)
    del argv  # matched only; never kept (it can hold secrets)
    return Proc(pid, ppid, start, comm, _readlink(pdir / "cwd"), agent, _threads(pdir), pgid, sid, image)


def snapshot(root: Path | str = "/proc", agents=DEFAULT_AGENTS) -> dict[tuple[int, int], Proc]:
    root = Path(root)
    out: dict[tuple[int, int], Proc] = {}
    for name in os.listdir(root):
        if not name.isdigit():
            continue
        p = read_proc(int(name), root, agents)
        if p is not None:
            out[(p.pid, p.start)] = p
    return out


def writable_files(pid: int, root: Path | str = "/proc") -> list[tuple[str, int]]:
    """(path, offset) of regular files the process holds open for writing (O_WRONLY or O_RDWR).

    Read from /proc only (fd links and fdinfo), never from the files' own filesystem, so a hung network
    mount cannot block the monitor. A file being appended or rewritten has a large offset.
    """
    pdir = Path(root) / str(pid)
    found: dict[str, int] = {}
    try:
        fds = os.listdir(pdir / "fd")
    except OSError:
        return []
    for fd in fds:
        try:
            target = clean(os.readlink(pdir / "fd" / fd))
            info = dict(line.split(":", 1) for line in _read(pdir / "fdinfo" / fd).splitlines() if ":" in line)
            flags, pos = int(info["flags"].strip(), 8), int(info["pos"].strip())
        except (OSError, KeyError, ValueError):
            continue
        if target.startswith("/") and not target.startswith(("/dev/", "/proc/", "/sys/")) and flags & 0o3 in (1, 2):
            found[target] = max(pos, found.get(target, 0))
    return sorted(found.items(), key=lambda kv: -kv[1])


REMOTE_FS = ("nfs", "nfs4", "cifs", "smb3", "smbfs", "9p", "ceph", "glusterfs", "davfs", "afs", "lustre", "gpfs",
             "ncpfs", "fuse", "fuseblk", "virtiofs", "coda", "orangefs", "beegfs", "ocfs2", "gfs2")
# a stat() there can hang (a network, cluster or user-space file system); "fuse" also matches every fuse.* type


def _unescape(field: str) -> str:
    return field.replace("\\040", " ").replace("\\011", "\t").replace("\\012", "\n").replace("\\134", "\\")


def mount_points(mounts: Path | str = "/proc/self/mounts") -> list[tuple[str, bool]]:
    """(mount point, may hang) for each mount point, longest first; empty when the table cannot be read. A
    point with several mounts (an automount trigger with NFS on it) may hang when any of them may."""
    points: dict[str, bool] = {}
    try:
        for line in _read(Path(mounts)).splitlines():
            parts = line.split()
            if len(parts) >= 3:
                mp = _unescape(parts[1])
                points[mp] = points.get(mp, False) or parts[2].split(".")[0] in REMOTE_FS
    except OSError:
        return []
    return sorted(points.items(), key=lambda m: -len(m[0]))


def _may_hang(path: str, mounts: list[tuple[str, bool]]) -> bool:
    for mp, remote in mounts:
        if path == mp or path.startswith(mp.rstrip("/") + "/"):
            return remote
    return False


_STAT_WORKERS: list = []  # stat threads of earlier calls; ones blocked on a hung mount count against the cap
MAX_STAT_WORKERS = 64


def rank_files(offsets: dict[str, int], timeout: float = 2.0, limit: int = 5000, workers: int = 16,
               mounts="/proc/self/mounts") -> list[str]:
    """Most recently modified first. stat() runs in at most `workers` daemon threads fed from one queue, with
    one shared deadline, so a hung network mount cannot block the monitor; at most MAX_STAT_WORKERS stay alive
    across calls, so retried alerts on a hung mount cannot pile up threads. Files not
    stat'ed in time follow, by largest offset (SQLite writes with pwrite, which leaves the offset at 0, so the
    offset alone would rank its files last). Every file is a candidate up to `limit`; files on network and
    FUSE mounts are stat'ed last, so a hung mount does not keep local files from being checked. `mounts`: the mount
    table's path, or a function that returns mount_points' list (macOS has no mount table file)."""
    import queue
    import threading
    import time

    paths = sorted(offsets, key=lambda f: -offsets[f])[:limit]
    mtimes: dict[str, float] = {}
    todo: queue.SimpleQueue = queue.SimpleQueue()
    table = mounts() if callable(mounts) else mount_points(mounts)
    for f in sorted(paths, key=lambda f: _may_hang(f, table)):  # stable: local first, each by offset
        todo.put(f)
    deadline = time.monotonic() + timeout

    def work() -> None:
        while time.monotonic() < deadline:
            try:
                path = todo.get_nowait()
            except queue.Empty:
                return
            try:
                mtimes[path] = os.stat(path).st_mtime
            except (OSError, ValueError):
                pass

    _STAT_WORKERS[:] = [w for w in _STAT_WORKERS if w.is_alive()]
    room = max(0, MAX_STAT_WORKERS - len(_STAT_WORKERS))
    pool = [threading.Thread(target=work, daemon=True) for _ in range(min(workers, len(paths), room))]
    for w in pool:
        w.start()
    _STAT_WORKERS.extend(pool)
    for w in pool:
        w.join(max(0.0, deadline - time.monotonic()))
    done = dict(mtimes)
    return sorted(paths, key=lambda f: (0, -done[f]) if f in done else (1, -offsets[f]))


def last_pid(path: Path | str = "/proc/sys/kernel/ns_last_pid") -> int | None:
    """The last pid the kernel handed out in this pid namespace; None when it cannot be read."""
    try:
        return int(_read(Path(path)).strip())
    except (OSError, ValueError):
        return None


def still_holds(pid: int, start: int, sid: int | None, root: Path | str = "/proc") -> bool:
    """Whether process (pid, start) is still alive in session id sid (sid None: in any session); False when it
    cannot be read."""
    try:
        text = _read(Path(root) / str(pid) / "stat")
        return parse_stat(text)[1] == start and (sid is None or parse_stat_ids(text)[1] == sid)
    except (OSError, ValueError, IndexError):
        return False


def boot_id(path: Path | str = "/proc/sys/kernel/random/boot_id") -> str | None:
    """This boot's id (a new one at every boot); None when it cannot be read."""
    try:
        return _read(Path(path)).strip() or None
    except OSError:
        return None


def disk_written_bytes(sys_block: Path | str = "/sys/block") -> int:
    """Bytes written since boot to whole disks (sectors written × 512), leaving out virtual devices."""
    total = 0
    sys_block = Path(sys_block)
    try:
        names = os.listdir(sys_block)
    except OSError:
        return 0
    for name in names:
        if name.startswith(SKIP_DISKS):
            continue
        try:
            total += int(_read(sys_block / name / "stat").split()[6]) * 512
        except (OSError, ValueError, IndexError):
            continue
    return total


def boot_ticks() -> int | None:
    """The kernel clock tick under way now, in the clock /proc/<pid>/stat start times use (since boot, suspend
    included); None when it cannot be read."""
    try:
        # integer nanoseconds, divided as the kernel does: a float product can round up across a tick
        return time.clock_gettime_ns(time.CLOCK_BOOTTIME) // (1_000_000_000 // os.sysconf("SC_CLK_TCK"))
    except (OSError, ValueError, AttributeError, ZeroDivisionError):
        return None
