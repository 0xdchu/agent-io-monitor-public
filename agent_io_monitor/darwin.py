"""macOS backend: the same Proc snapshots as procfs, read through libproc and sysctl (ctypes, stdlib only).

Read-only toward other processes, never keeps command lines. Counters are per process, from
proc_pid_rusage(RUSAGE_INFO_V4).ri_logical_writes, which on macOS (checked on 27.2, see the AIM-23 plan):
- counts each write to a file when it is made, charged to the writer, also into a file kept open that the kernel
  flushes later (ri_diskio_byteswritten reads 0 for that: a leaking log, owner decision 2026-12-17);
- counts every rewrite of the same bytes (more than reaches the disk, where Linux counts what is written back);
- counts nothing for /dev/null, never includes what reaped children wrote, so nothing is counted twice;
- keeps counting across exec (no reset), so Proc.image is left empty: an exec needs no new baseline.
Start times (Proc.start) are microseconds of wall time, as the kernel records them at fork.
"""
from __future__ import annotations

import ctypes
import errno
import os
import plistlib
import queue
import subprocess
import sys
import threading
import time

from agent_io_monitor.procfs import DEFAULT_AGENTS, REMOTE_FS, Proc, SnapshotError, clean, match_agent

# <sys/proc_info.h>, <libproc.h>, <sys/resource.h>, <sys/sysctl.h>, <sys/mount.h>
PROC_PIDLISTFDS = 1
PROC_PIDTBSDINFO = 3
PROC_PIDVNODEPATHINFO = 9
PROC_PIDFDVNODEPATHINFO = 2
PROX_FDTYPE_VNODE = 1
RUSAGE_INFO_V4 = 4
RUSAGE_V4_SIZE, RU_DISKIO_WRITTEN, RU_LOGICAL_WRITES = 296, 152, 232  # struct rusage_info_v4, from the compiler
FWRITE = 0x2  # fi_openflags hold the kernel's FREAD/FWRITE, not O_ flags
CTL_KERN, KERN_ARGMAX, KERN_PROC, KERN_PROCARGS2 = 1, 8, 14, 49
KERN_PROC_ALL, KERN_PROC_PID = 0, 1
# struct kinfo_proc (64-bit, the same on arm64 and x86_64), offsets from the compiler on macOS 27.2 (AIM-23 plan)
KINFO_SIZE, KI_START, KI_STAT, KI_PID, KI_COMM, KI_PPID, KI_PGID = 648, 0, 36, 40, 243, 560, 564
SZOMB = 5
MNT_LOCAL, MNT_NOWAIT = 0x1000, 2
MAXPATHLEN = 1024
VNODE_INFO_SIZE = 152  # struct vnode_info: the path follows it in struct vnode_info_path
VNODE_PATHINFO_SIZE = 2 * (VNODE_INFO_SIZE + MAXPATHLEN)  # struct proc_vnodepathinfo (cwd, then root)
FILEINFO_SIZE = 24  # struct proc_fileinfo
VNODE_FDINFOWITHPATH_SIZE = FILEINFO_SIZE + VNODE_INFO_SIZE + MAXPATHLEN
STATFS_SIZE = 2168  # struct statfs (64-bit inodes)
REMOTE_FS_MAC = REMOTE_FS + ("macfuse", "osxfuse", "fusefs", "smbfs", "afpfs", "webdav", "autofs", "ftp", "cddafs")
# a stat() there can hang: network and user-space file systems; autofs triggers a mount on first access
LAUNCHD_LABEL = "com.0xdchu.agent-io-monitor"  # the launchd user agent install-macos.sh writes
VIRTUAL_DISK = "Virtual Interface"  # disk images (.dmg, .sparsebundle): their writes also reach a real disk
VNODE_DEADLINE = 2.0  # seconds a folder or open-files read may take before its process is given up (owner 2026-12-21)


class BsdInfo(ctypes.Structure):  # struct proc_bsdinfo
    _fields_ = [("flags", ctypes.c_uint32), ("status", ctypes.c_uint32), ("xstatus", ctypes.c_uint32),
                ("pid", ctypes.c_uint32), ("ppid", ctypes.c_uint32), ("uid", ctypes.c_uint32),
                ("gid", ctypes.c_uint32), ("ruid", ctypes.c_uint32), ("rgid", ctypes.c_uint32),
                ("svuid", ctypes.c_uint32), ("svgid", ctypes.c_uint32), ("rfu_1", ctypes.c_uint32),
                ("comm", ctypes.c_char * 16), ("name", ctypes.c_char * 32), ("nfiles", ctypes.c_uint32),
                ("pgid", ctypes.c_uint32), ("pjobc", ctypes.c_uint32), ("e_tdev", ctypes.c_uint32),
                ("e_tpgid", ctypes.c_uint32), ("nice", ctypes.c_int32), ("start_tvsec", ctypes.c_uint64),
                ("start_tvusec", ctypes.c_uint64)]


class FdInfo(ctypes.Structure):  # struct proc_fdinfo
    _fields_ = [("fd", ctypes.c_int32), ("fdtype", ctypes.c_uint32)]


_LIB = None


def lib():
    """libSystem (libproc and sysctl), loaded on first use so that importing this module works on Linux too."""
    global _LIB
    if _LIB is None:
        _LIB = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
    return _LIB


GONE = (errno.ESRCH, errno.ENOENT)
HIDDEN = (errno.EPERM, errno.EACCES)


def _err() -> int:
    return ctypes.get_errno()


def parse_kinfo(raw: bytes) -> list[tuple[int, int, int, int, str, bool]]:
    """(pid, ppid, pgid, start in µs, comm, zombie) per struct kinfo_proc record."""
    out = []
    order = sys.byteorder
    for i in range(len(raw) // KINFO_SIZE):
        rec = raw[i * KINFO_SIZE:(i + 1) * KINFO_SIZE]
        pid = int.from_bytes(rec[KI_PID:KI_PID + 4], order, signed=True)
        sec = int.from_bytes(rec[KI_START:KI_START + 8], order, signed=True)
        usec = int.from_bytes(rec[KI_START + 8:KI_START + 12], order, signed=True)
        comm = clean(rec[KI_COMM:KI_COMM + 17].split(b"\0", 1)[0].decode("utf-8", "surrogateescape"))
        out.append((pid, int.from_bytes(rec[KI_PPID:KI_PPID + 4], order, signed=True),
                    int.from_bytes(rec[KI_PGID:KI_PGID + 4], order, signed=True), sec * 1_000_000 + usec, comm,
                    rec[KI_STAT] == SZOMB))
    return out


def _kinfo(mib: list[int]) -> bytes:
    arr = (ctypes.c_int * len(mib))(*mib)
    for _ in range(8):  # the table may grow between asking its size and reading it
        size = ctypes.c_size_t(0)
        if lib().sysctl(arr, len(mib), None, ctypes.byref(size), None, 0) != 0:
            e = _err()
            raise SnapshotError(e or errno.EIO, f"sysctl kern.proc: {os.strerror(e or errno.EIO)}")
        size.value += 64 * KINFO_SIZE
        buf = ctypes.create_string_buffer(size.value)
        if lib().sysctl(arr, len(mib), buf, ctypes.byref(size), None, 0) == 0:
            return buf.raw[:size.value]
        e = _err()
        if e != errno.ENOMEM:
            raise SnapshotError(e or errno.EIO, f"sysctl kern.proc: {os.strerror(e or errno.EIO)}")
    raise SnapshotError(errno.EAGAIN, "sysctl kern.proc: the process table kept growing")


def process_table() -> list[tuple[int, int, int, int, str, bool]]:
    """Every process, every user's (libproc describes only this user's), from one sysctl: what ps reads."""
    return [e for e in parse_kinfo(_kinfo([CTL_KERN, KERN_PROC, KERN_PROC_ALL, 0])) if e[0] > 0]
    # pid 0 is the kernel, and getsid(0) would mean the caller


def entry(pid: int) -> tuple[int, int, int, int, str, bool] | None:
    """One process's table entry; None when it is gone (the kernel then returns no record, without an error).
    SnapshotError on a real failure: the caller skips the sample rather than take a live process for gone."""
    found = parse_kinfo(_kinfo([CTL_KERN, KERN_PROC, KERN_PROC_PID, pid]))
    return found[0] if found and found[0][0] == pid else None


def bsdinfo(pid: int) -> BsdInfo | None:
    """The process's BSD info; None when it is gone (or a zombie, which libproc no longer describes)."""
    info = BsdInfo()
    ctypes.set_errno(0)
    n = lib().proc_pidinfo(pid, PROC_PIDTBSDINFO, ctypes.c_uint64(0), ctypes.byref(info), ctypes.sizeof(info))
    if n == ctypes.sizeof(info):
        return info
    e = _err()
    if n <= 0 and e not in GONE + HIDDEN + (0,):
        raise SnapshotError(e, f"proc_pidinfo bsdinfo: {os.strerror(e)}")
    return None


def start_of(info: BsdInfo) -> int:
    return info.start_tvsec * 1_000_000 + info.start_tvusec


def written(pid: int) -> int | None:
    """Bytes the process has written to files since it started (ri_logical_writes); None when the kernel hides it
    (another user's) or the process is gone."""
    buf = (ctypes.c_uint8 * RUSAGE_V4_SIZE)()
    ctypes.set_errno(0)
    if lib().proc_pid_rusage(pid, RUSAGE_INFO_V4, buf) == 0:
        return int.from_bytes(bytes(buf[RU_LOGICAL_WRITES:RU_LOGICAL_WRITES + 8]), sys.byteorder)
    e = _err()
    if e in HIDDEN or e in GONE or e == 0:
        return None
    raise SnapshotError(e, f"proc_pid_rusage: {os.strerror(e)}")


def _path_at(buf, offset: int) -> str:
    raw = bytes(buf[offset:offset + MAXPATHLEN]).split(b"\0", 1)[0]
    return clean(raw.decode("utf-8", "surrogateescape"))


class Bounded:
    """Runs a libproc read that may block in the kernel, up to `seconds`. The folder and open-file reads stat each
    vnode on its own file system (XNU proc_info.c, vn_stat), so a process sitting in a hung network mount could
    stop every sample. A read that has not returned in time gives its default, and its process (pid, start) is
    marked stuck: never read again by these calls. The worker thread caught in the kernel is left behind (a daemon,
    never joined, so the service still exits) and ends once its read returns; a new one serves the next read: at
    most one thread per process still stuck in the kernel."""

    def __init__(self, seconds: float = VNODE_DEADLINE):
        self.seconds = seconds
        self.stuck: set[tuple[int, int]] = set()
        self._jobs = None
        self._lock = threading.Lock()

    @staticmethod
    def _work(jobs):
        while True:
            job = jobs.get()
            if job is None:  # given up while it read: its late result was discarded, and it ends here
                return
            fn, arg, box, done = job
            try:
                box.append((True, fn(arg)))
            except BaseException as e:  # handed back to the caller, as if called there
                box.append((False, e))
            done.set()

    def call(self, key: tuple[int, int], fn, arg, default):
        with self._lock:  # one read at a time: the service samples from one thread, doctor and once too
            if key in self.stuck:
                return default
            if self._jobs is None:
                jobs = queue.SimpleQueue()
                threading.Thread(target=self._work, args=(jobs,), name="aim-libproc", daemon=True).start()
                self._jobs = jobs  # only once its worker runs
            box: list = []
            done = threading.Event()
            self._jobs.put((fn, arg, box, done))
            if not done.wait(self.seconds):
                self.stuck.add(key)
                self._jobs.put(None)  # its worker is caught in the kernel: left behind, to end when the read returns
                self._jobs = None
                return default
        ok, value = box[0]
        if ok:
            return value
        raise value

    def forget(self, live) -> None:
        """Keep only the stuck processes still listed, so the set does not grow with every exited process."""
        with self._lock:
            self.stuck &= set(live)


BOUNDED = Bounded()


def cwd_of(pid: int) -> str:
    buf = (ctypes.c_char * VNODE_PATHINFO_SIZE)()
    n = lib().proc_pidinfo(pid, PROC_PIDVNODEPATHINFO, ctypes.c_uint64(0), buf, VNODE_PATHINFO_SIZE)
    if n != VNODE_PATHINFO_SIZE:
        return "?"
    return _path_at(buf, VNODE_INFO_SIZE) or "?"


def _argmax() -> int:
    mib = (ctypes.c_int * 2)(CTL_KERN, KERN_ARGMAX)
    value, size = ctypes.c_int(0), ctypes.c_size_t(ctypes.sizeof(ctypes.c_int))
    if lib().sysctl(mib, 2, ctypes.byref(value), ctypes.byref(size), None, 0) != 0 or value.value <= 0:
        return 1 << 20
    return value.value


def parse_procargs(raw: bytes) -> list[str]:
    """argv from a KERN_PROCARGS2 buffer: argc (int32), the exec path with its NUL padded with NULs to a multiple of 8
    bytes (measured on macOS 27.2: paths of 56 to 64 bytes, AIM-23 plan), then argc strings (the environment follows;
    it is never read). Only the first two arguments are returned, an empty one as "": all agent matching needs. The
    padding rule is what lets an empty argv[0] be told from the padding; where it does not hold, nothing is read, so
    the environment never is."""
    if len(raw) < 4:
        return []
    argc = int.from_bytes(raw[:4], sys.byteorder, signed=True)
    area = raw[4:]
    end = area.find(b"\0")
    if end < 0 or argc <= 0:
        return []
    start = (end + 1 + 7) // 8 * 8
    if start > len(area) or area[end:start].strip(b"\0"):
        return []  # not the kernel's layout (a process that rewrote its argument area): match by name alone
    args = area[start:].split(b"\0")[:min(argc, 2)]
    return [a.decode("utf-8", "replace") for a in args]


def argv_head(pid: int) -> list[str]:
    """The process's first two arguments; [] when hidden (another user's) or gone."""
    size = ctypes.c_size_t(_argmax())
    buf = ctypes.create_string_buffer(size.value)
    mib = (ctypes.c_int * 3)(CTL_KERN, KERN_PROCARGS2, pid)
    if lib().sysctl(mib, 3, buf, ctypes.byref(size), None, 0) != 0:
        return []
    return parse_procargs(buf.raw[:size.value])


def matchable(argv: list[str]) -> list[str]:
    """argv for match_agent: macOS runs a python script as .../Python.app/Contents/MacOS/Python <script>, so that
    argv[0] is spelled `python` for the interpreter check (Linux matching stays as it is)."""
    if argv and os.path.basename(argv[0]) == "Python":
        return [argv[0][:-len("Python")] + "python"] + argv[1:]
    return argv


def read_proc(e: tuple[int, int, int, int, str, bool], agents) -> Proc | None:
    """The Proc of one table entry; None when it exited, or its pid went to another process, while being read."""
    pid, ppid, pgid, start, comm, _zombie = e
    try:
        sid = os.getsid(pid)
    except OSError as err:
        if err.errno in GONE:  # also a zombie (exited, not reaped): it writes nothing and leads no live process
            return None
        raise SnapshotError(err.errno, f"getsid: {err}") from err
    info = bsdinfo(pid)  # this user's processes only: the longer name (comm is cut at 16 bytes)
    if info is not None and start_of(info) == start and info.name:
        comm = clean(info.name.decode("utf-8", "surrogateescape"))
    argv = matchable(argv_head(pid))
    agent = match_agent(comm, argv, agents)
    del argv  # matched only; never kept (it can hold secrets)
    w = written(pid)
    cwd = BOUNDED.call((pid, start), cwd_of, pid, "?")
    again = entry(pid)  # the same process all along: a pid that exited and was handed out again is skipped
    if again is None or again[3] != start:
        return None
    return Proc(pid, ppid, start, comm, cwd, agent, ((pid, w),), pgid, sid, ())


def snapshot(agents=DEFAULT_AGENTS) -> dict[tuple[int, int], Proc]:
    out: dict[tuple[int, int], Proc] = {}
    table = process_table()
    for e in table:
        p = read_proc(e, agents)
        if p is not None:
            out[(p.pid, p.start)] = p
    BOUNDED.forget((e[0], e[3]) for e in table)
    return out


def still_holds(pid: int, start: int, sid: int | None) -> bool:
    """Whether process (pid, start) is still alive in session id sid (sid None: in any session)."""
    try:
        e = entry(pid)
        if e is None or e[3] != start:
            return False
        return sid is None or os.getsid(pid) == sid
    except OSError:
        return False


def writable_files(pid: int) -> list[tuple[str, int]]:
    """(path, offset) of regular files the process holds open for writing, most written first; none for a process
    whose reads went past the deadline (Bounded: each file's vnode is stat'ed on its own file system)."""
    try:
        e = entry(pid)
    except OSError:
        return []
    if e is None:
        return []
    return BOUNDED.call((pid, e[3]), _writable_files, pid, [])


def _writable_files(pid: int) -> list[tuple[str, int]]:
    try:
        need = lib().proc_pidinfo(pid, PROC_PIDLISTFDS, ctypes.c_uint64(0), None, 0)
        if need <= 0:
            return []
        fds = (FdInfo * (need // ctypes.sizeof(FdInfo) + 32))()
        got = lib().proc_pidinfo(pid, PROC_PIDLISTFDS, ctypes.c_uint64(0), fds, ctypes.sizeof(fds))
    except OSError:
        return []
    found: dict[str, int] = {}
    buf = (ctypes.c_char * VNODE_FDINFOWITHPATH_SIZE)()
    for fd in fds[:max(0, got) // ctypes.sizeof(FdInfo)]:
        if fd.fdtype != PROX_FDTYPE_VNODE:
            continue
        if lib().proc_pidfdinfo(pid, fd.fd, PROC_PIDFDVNODEPATHINFO, buf, VNODE_FDINFOWITHPATH_SIZE) \
                != VNODE_FDINFOWITHPATH_SIZE:
            continue
        raw = bytes(buf[:FILEINFO_SIZE])
        flags = int.from_bytes(raw[0:4], sys.byteorder)
        pos = int.from_bytes(raw[8:16], sys.byteorder, signed=True)
        path = _path_at(buf, FILEINFO_SIZE + VNODE_INFO_SIZE)
        if path.startswith("/") and not path.startswith("/dev/") and flags & FWRITE:
            found[path] = max(pos, found.get(path, 0))
    return sorted(found.items(), key=lambda kv: -kv[1])


def parse_mounts(raw: bytes, count: int) -> list[tuple[str, bool]]:
    """(mount point, may hang) from `count` struct statfs records, longest first."""
    points: dict[str, bool] = {}
    for i in range(count):
        rec = raw[i * STATFS_SIZE:(i + 1) * STATFS_SIZE]
        if len(rec) < STATFS_SIZE:
            break
        flags = int.from_bytes(rec[64:68], sys.byteorder)
        fstype = rec[72:88].split(b"\0", 1)[0].decode("ascii", "replace")
        mp = clean(rec[88:88 + MAXPATHLEN].split(b"\0", 1)[0].decode("utf-8", "surrogateescape"))
        remote = not flags & MNT_LOCAL or fstype in REMOTE_FS_MAC or fstype.startswith("fuse")
        points[mp] = points.get(mp, False) or remote
    return sorted(points.items(), key=lambda m: -len(m[0]))


def mount_points() -> list[tuple[str, bool]]:
    """(mount point, may hang) for each mount, longest first; empty when the table cannot be read. Read with
    MNT_NOWAIT: the kernel's cached figures, so a hung network mount is never asked."""
    try:
        try:
            fn = lib()["getfsstat$INODE64"]  # Intel: the 64-bit inode struct; Apple silicon has only that one
        except AttributeError:
            fn = lib().getfsstat
        n = fn(None, 0, MNT_NOWAIT)
        if n <= 0:
            return []
        buf = ctypes.create_string_buffer(STATFS_SIZE * (n + 8))
        n = fn(buf, len(buf), MNT_NOWAIT)
        return parse_mounts(buf.raw, max(0, n))
    except OSError:
        return []


def rank_files(offsets: dict[str, int], **kw) -> list[str]:
    from agent_io_monitor import procfs
    return procfs.rank_files(offsets, mounts=mount_points, **kw)


def parse_ioreg(raw: bytes) -> int:
    """Bytes written since boot to every block storage device in `ioreg -a -l -r -c IOBlockStorageDevice -d 2` output,
    leaving out disk images (their writes also reach the disk that holds them)."""
    devices = plistlib.loads(raw)
    if not isinstance(devices, list):
        raise ValueError("ioreg: not a list of devices")
    total = 0
    for dev in devices:
        if not isinstance(dev, dict):
            continue
        proto = dev.get("Protocol Characteristics") or {}
        if isinstance(proto, dict) and proto.get("Physical Interconnect") == VIRTUAL_DISK:
            continue
        for child in dev.get("IORegistryEntryChildren") or ():
            stats = child.get("Statistics") if isinstance(child, dict) else None
            if isinstance(stats, dict) and isinstance(stats.get("Bytes (Write)"), int):
                total += stats["Bytes (Write)"]
    return total


_last_disk: int | None = None


def disk_written_bytes(run=subprocess.run) -> int | None:
    """Bytes written since boot to physical disks; when ioreg fails, the last value read, or None before any (the
    service then logs no whole-disk figure for that sample, instead of everything written since boot). Never
    raises: a whole-disk figure must not stop a sample."""
    global _last_disk
    try:
        p = run(["/usr/sbin/ioreg", "-a", "-l", "-r", "-c", "IOBlockStorageDevice", "-d", "2"], capture_output=True,
                timeout=10)
        if p.returncode == 0:
            _last_disk = parse_ioreg(p.stdout)
    except Exception:  # an odd answer (malformed XML: ExpatError, a top level that is not a list: TypeError)
        pass
    return _last_disk


def boot_id() -> str | None:
    """This boot's id (kern.bootsessionuuid, new at every boot); None when it cannot be read."""
    try:
        size = ctypes.c_size_t(64)
        buf = ctypes.create_string_buffer(64)
        if lib().sysctlbyname(b"kern.bootsessionuuid", buf, ctypes.byref(size), None, 0) != 0:
            return None
        return buf.value.decode("ascii", "replace").strip() or None
    except OSError:
        return None


def last_pid(spawn=os.posix_spawn) -> int | None:
    """The last pid the kernel handed out: macOS has no counter to read (Linux has ns_last_pid), but it hands out
    pids in order, so the pid of a process started now is that counter. Starts /usr/bin/true and reaps it;
    None when it cannot."""
    try:
        pid = spawn("/usr/bin/true", ["true"], {})
    except OSError:
        return None
    try:
        os.waitpid(pid, 0)
    except OSError:
        pass
    return pid


def now_ticks() -> int:
    """The time now, in the unit of Proc.start (microseconds of wall time)."""
    return time.time_ns() // 1000


def counters_readable() -> tuple[bool, str]:
    """Whether this process can read its own write counter (the doctor's check)."""
    try:
        w = written(os.getpid())
    except OSError as e:
        return False, f"proc_pid_rusage failed ({type(e).__name__})"
    return (True, "proc_pid_rusage ri_logical_writes is readable") if w is not None else \
        (False, "proc_pid_rusage refused this process's own counter")
