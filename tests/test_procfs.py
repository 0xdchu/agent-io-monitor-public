import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

from agent_io_monitor import procfs
from tests.helpers import temp_dir

IO = "rchar: 1\nwchar: 2\nsyscr: 3\nsyscw: 4\nread_bytes: 5\nwrite_bytes: {w}\ncancelled_write_bytes: 0\n"


def make_proc(root, pid, ppid, comm, argv, write, threads, start=None, cwd="/home/u/repo", fds=(), sid=0):
    d = root / str(pid)
    (d / "task").mkdir(parents=True)
    start = start if start is not None else pid * 7
    rest = ["S", str(ppid), "0", str(sid)] + ["0"] * 15 + [str(start)] + ["0"] * 3 + ["4096", "0", "777"] + ["0"] * 14
    (d / "stat").write_text(f"{pid} ({comm}) " + " ".join(rest) + "\n")
    (d / "comm").write_text(comm + "\n")
    (d / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
    (d / "io").write_text(IO.format(w=write))
    os.symlink(cwd, d / "cwd")
    for tid, w in threads.items():
        (d / "task" / str(tid)).mkdir()
        (d / "task" / str(tid) / "io").write_text(IO.format(w=w))
    (d / "fd").mkdir()
    (d / "fdinfo").mkdir()
    for n, fd in enumerate(fds):
        path, flags, pos = (fd + (0,))[:3]
        os.symlink(path, d / "fd" / str(n))
        (d / "fdinfo" / str(n)).write_text(f"pos:\t{pos}\nflags:\t{flags}\nmnt_id:\t1\n")
    return d


class ParseTest(unittest.TestCase):
    def test_parse_stat_handles_spaces_and_parens_in_comm(self):
        rest = ["S", "42"] + ["0"] * 17 + ["98765"] + ["0"] * 5
        ppid, start, comm = procfs.parse_stat("7 (a b) (c)) " + " ".join(rest))
        self.assertEqual((ppid, start, comm), (42, 98765, "a b) (c)"))

    def test_parse_io(self):
        self.assertEqual(procfs.parse_io(IO.format(w=123)), 123)

    def test_match_agent(self):
        agents = procfs.DEFAULT_AGENTS
        self.assertEqual(procfs.match_agent("claude", ["claude"], agents), "claude")
        self.assertEqual(procfs.match_agent("claude.exe", ["x"], agents), "claude")
        self.assertEqual(procfs.match_agent("node", ["/usr/bin/node", "/opt/bin/gemini", "-p"], agents), "gemini")
        self.assertEqual(procfs.match_agent("MainThread", ["/x/bin/opencode"], agents), "opencode")
        self.assertIsNone(procfs.match_agent("node", ["/usr/bin/node", "server.js"], agents))
        self.assertIsNone(procfs.match_agent("bash", ["bash", "-c", "claude -p hi"], agents))
        self.assertEqual(procfs.match_agent("omlx-server", ["/opt/homebrew/bin/omlx-server"], agents), "omlx-server")

    def test_default_agent_list(self):
        self.assertEqual(set(procfs.DEFAULT_AGENTS),
                         {"claude", "codex", "agy", "antigravity", "gemini", "opencode", "cursor-agent", "hermes",
                          "omlx-server"})  # omlx-server: AIM-28, owner 2026-12-23


class SnapshotTest(unittest.TestCase):
    def setUp(self):
        self.root = temp_dir(self)

    def test_snapshot_reads_processes_and_threads(self):
        make_proc(self.root, 100, 1, "claude", ["claude", "--settings", "SECRET-TOKEN"], 900, {100: 300, 101: 200})
        make_proc(self.root, 200, 100, "bash", ["bash"], 50, {200: 50})
        (self.root / "self").mkdir()  # non-numeric entries are ignored
        snap = procfs.snapshot(self.root)
        p = snap[(100, 700)]
        self.assertEqual((p.ppid, p.comm, p.agent, p.threads, p.cwd),
                         (1, "claude", "claude", ((100, 300), (101, 200)), "/home/u/repo"))
        self.assertIsNone(snap[(200, 1400)].agent)
        self.assertEqual(snap[(200, 1400)].threads, ((200, 50),))  # every process's threads are read
        self.assertNotIn("SECRET-TOKEN", repr(snap))

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "chmod 0 hides nothing from root")
    def test_vanished_process_is_skipped_and_hidden_threads_read_none(self):
        make_proc(self.root, 100, 1, "claude", ["claude"], 1, {100: 1})
        d = make_proc(self.root, 300, 1, "codex", ["codex"], 1, {300: 1, 301: 7})
        (d / "task" / "300" / "io").chmod(0)  # EACCES: another user's process, or a setuid exec
        (d / "cmdline").chmod(0)
        e = make_proc(self.root, 400, 1, "bash", ["bash"], 1, {400: 1})
        (e / "stat").unlink()  # exited while listed
        snap = procfs.snapshot(self.root)
        self.assertEqual(sorted(snap), [(100, 700), (300, 2100)])
        self.assertEqual(snap[(300, 2100)].threads, ((300, None), (301, 7)))
        self.assertEqual(snap[(300, 2100)].agent, "codex")  # matched by name; its cmdline is hidden too

    def test_non_utf8_paths_are_cleaned(self):
        bad = "/home/u/r\udcffepo"  # the byte 0xff, as os.readlink returns it
        make_proc(self.root, 100, 1, "agy", ["agy"], 1, {100: 1}, cwd=bad, fds=[(bad + "/log", "0100001")])
        p = procfs.snapshot(self.root)[(100, 700)]
        p.cwd.encode("utf-8")
        self.assertEqual(p.cwd, "/home/u/r\ufffdepo")
        procfs.writable_files(100, self.root)[0][0].encode("utf-8")

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "chmod 0 hides nothing from root")
    def test_zombie_is_listed_with_hidden_threads(self):
        d = make_proc(self.root, 300, 100, "rustc", ["rustc"], 1, {300: 1})
        (d / "stat").write_text("300 (rustc) Z 100 " + " ".join(["0"] * 17 + ["2100"] + ["0"] * 20) + "\n")
        (d / "task" / "300" / "io").chmod(0)  # EACCES, as the kernel does for a zombie
        p = procfs.snapshot(self.root)[(300, 2100)]
        self.assertEqual((p.ppid, p.threads), (100, ((300, None),)))

    def test_agent_threads_are_listed(self):
        make_proc(self.root, 100, 1, "codex", ["codex"], 9, {100: 4, 101: 5})
        self.assertEqual(procfs.snapshot(self.root)[(100, 700)].threads, ((100, 4), (101, 5)))

    def test_writable_files_largest_offset_first_without_touching_the_files(self):
        # none of these paths exists: only /proc is read, so a hung network mount cannot block
        make_proc(self.root, 100, 1, "agy", ["agy"], 1, {100: 1},
                  fds=[("/home/u/db.sqlite", "0100002", 4096), ("/home/u/read.txt", "0100000", 9_999_999),
                       ("socket:[123]", "02"), ("/dev/pts/3", "0100001", 50_000_000),
                       ("/home/u/.gemini/task-1.log", "0100001", 1_710_000_000)])
        self.assertEqual(procfs.writable_files(100, self.root),
                         [("/home/u/.gemini/task-1.log", 1_710_000_000), ("/home/u/db.sqlite", 4096)])

    def test_rank_files_recent_first_then_offset_and_a_hung_stat_does_not_block(self):
        import time
        db, log = self.root / "state.sqlite", self.root / "old.log"
        db.write_text("x")
        log.write_text("y")
        os.utime(log, (1, 1))
        os.utime(db, (2_000_000_000, 2_000_000_000))
        hung = "/mnt/nfs/hung.log"
        real = os.stat

        def slow(path, *a, **kw):
            if str(path) == hung:
                time.sleep(1.0)
            return real(path, *a, **kw)
        os.stat = slow
        try:
            t0 = time.monotonic()
            ranked = procfs.rank_files({str(db): 0, str(log): 50, "/gone/x.log": 10, hung: 99}, timeout=0.2)
            took = time.monotonic() - t0
        finally:
            os.stat = real
        self.assertLess(took, 0.6)
        self.assertEqual(ranked, [str(db), str(log), hung, "/gone/x.log"])

    def test_rank_files_ranks_more_than_two_hundred_files_by_mtime(self):
        # 250 idle logs with large offsets and one hot SQLite file at offset 0 (pwrite)
        offsets = {}
        for i in range(250):
            f = self.root / f"idle{i}.log"
            f.write_text("x")
            os.utime(f, (1, 1))
            offsets[str(f)] = 1_000_000 + i
        db = self.root / "state.sqlite"
        db.write_text("x")
        os.utime(db, (2_000_000_000, 2_000_000_000))
        offsets[str(db)] = 0
        ranked = procfs.rank_files(offsets)
        self.assertEqual(ranked[0], str(db))
        self.assertEqual(len(ranked), 251)

    def test_rank_files_uses_a_bounded_number_of_threads_on_a_hung_mount(self):
        import threading
        import time
        hung = {f"/mnt/nfs/hung{i}.log": 100 + i for i in range(40)}
        real = os.stat

        def slow(path, *a, **kw):
            if str(path).startswith("/mnt/nfs/"):
                time.sleep(0.5)
            return real(path, *a, **kw)
        before = threading.active_count()
        os.stat = slow
        try:
            t0 = time.monotonic()
            ranked = procfs.rank_files(hung, timeout=0.1)
            took = time.monotonic() - t0
            extra = threading.active_count() - before
        finally:
            os.stat = real
        self.assertLess(took, 0.4)
        self.assertLessEqual(extra, 16)
        self.assertEqual(ranked[0], "/mnt/nfs/hung39.log")  # none stat'ed in time: largest offset first
        time.sleep(0.6)  # let the blocked workers finish before other tests count threads

    def test_local_files_are_checked_before_files_on_a_network_mount(self):
        import threading
        import time
        mounts = self.root / "mounts"
        mounts.write_text("/dev/nvme0n1p2 / ext4 rw 0 0\nsrv:/x /mnt/nfs nfs4 rw 0 0\n"
                          "sshfs#u@h: /mnt/remote\\040dir fuse.sshfs rw 0 0\n")
        db = self.root / "state.sqlite"
        db.write_text("x")
        os.utime(db, (2_000_000_000, 2_000_000_000))
        offsets = {f"/mnt/nfs/hung{i}.log": 1000 + i for i in range(20)}
        offsets.update({f"/mnt/remote dir/hung{i}.log": 2000 + i for i in range(20)})
        offsets[str(db)] = 0
        release = threading.Event()
        real = os.stat

        def hang(path, *a, **kw):
            if str(path).startswith("/mnt/"):
                release.wait(5)
            return real(path, *a, **kw)
        os.stat = hang
        try:
            ranked = procfs.rank_files(offsets, timeout=0.2, mounts=mounts)
        finally:
            release.set()
            os.stat = real
        self.assertEqual(ranked[0], str(db))
        time.sleep(0.2)

    def local_first(self, table, hung_dirs):
        """True when a local file at offset 0 is ranked first while every file under hung_dirs hangs."""
        import threading
        import time
        mounts = self.root / "mounts"
        mounts.write_text(table)
        db = self.root / "state.sqlite"
        db.write_text("x")
        os.utime(db, (2_000_000_000, 2_000_000_000))
        offsets = {f"{d}/hung{i}.log": 1000 + i for d in hung_dirs for i in range(20)}
        offsets[str(db)] = 0
        release = threading.Event()
        real = os.stat

        def hang(path, *a, **kw):
            if str(path).startswith("/mnt/"):
                release.wait(5)
            return real(path, *a, **kw)
        os.stat = hang
        try:
            ranked = procfs.rank_files(offsets, timeout=0.2, mounts=mounts)
        finally:
            release.set()
            os.stat = real
        time.sleep(0.1)  # let the released threads finish before the next call counts them
        return ranked[0] == str(db)

    def test_files_under_an_automount_trigger_with_nfs_on_it_come_after_local_files(self):
        table = ("/dev/nvme0n1p2 / ext4 rw 0 0\nsystemd-1 /mnt/nas autofs rw 0 0\n"
                 "nas:/v /mnt/nas nfs4 rw 0 0\nnas:/w /mnt/b nfs4 rw 0 0\nsystemd-2 /mnt/b autofs rw 0 0\n")
        self.assertTrue(self.local_first(table, ["/mnt/nas"]))
        self.assertTrue(self.local_first(table, ["/mnt/b"]))

    def test_files_on_every_hang_prone_mount_type_come_after_local_files(self):
        for fs in ("fuseblk", "virtiofs", "coda", "orangefs", "beegfs", "ocfs2", "gfs2"):
            with self.subTest(fs=fs):
                table = f"/dev/nvme0n1p2 / ext4 rw 0 0\nsrc /mnt/{fs} {fs} rw 0 0\n"
                self.assertTrue(self.local_first(table, [f"/mnt/{fs}"]))

    def test_last_pid_and_boot_id_are_read_or_none(self):
        (self.root / "ns_last_pid").write_text("72493\n")
        (self.root / "boot_id").write_text("5b0c2f1e-aaaa-bbbb-cccc-000000000001\n")
        self.assertEqual(procfs.last_pid(self.root / "ns_last_pid"), 72493)
        self.assertEqual(procfs.boot_id(self.root / "boot_id"), "5b0c2f1e-aaaa-bbbb-cccc-000000000001")
        self.assertIsNone(procfs.last_pid(self.root / "missing"))
        self.assertIsNone(procfs.boot_id(self.root / "missing"))
        (self.root / "bad").write_text("x")
        self.assertIsNone(procfs.last_pid(self.root / "bad"))

    def test_retried_alerts_on_a_hung_mount_do_not_pile_up_threads(self):
        import threading
        import time
        release = threading.Event()
        real = os.stat

        def hang(path, *a, **kw):
            if str(path).startswith("/mnt/nfs/"):
                release.wait(5)
            return real(path, *a, **kw)
        before = threading.active_count()
        os.stat = hang
        try:
            for _ in range(8):  # a failed send is retried every sample, ranking the files again
                procfs.rank_files({f"/mnt/nfs/hung{i}.log": i for i in range(40)}, timeout=0.01)
            extra = threading.active_count() - before
        finally:
            release.set()
            os.stat = real
        self.assertLessEqual(extra, procfs.MAX_STAT_WORKERS)
        time.sleep(0.2)

    def test_unexpected_read_error_raises_instead_of_dropping_the_process(self):
        d = make_proc(self.root, 100, 1, "claude", ["claude"], 1, {100: 1})
        (d / "task" / "100" / "io").unlink()
        (d / "task" / "100" / "io").mkdir()  # reading it fails with EISDIR, which is neither gone nor hidden
        with self.assertRaises(procfs.SnapshotError):
            procfs.snapshot(self.root)

    def test_masked_addresses_mean_no_image(self):
        rest = ["S", "1", "0", "0"] + ["0"] * 15 + ["5"] + ["0"] * 3 + ["1", "1", "0"] + ["0"] * 14
        self.assertEqual(procfs.parse_stat_ids("9 (x) " + " ".join(rest)), (0, 0, ()))
        rest[23], rest[25] = "4096", "777"
        self.assertEqual(procfs.parse_stat_ids("9 (x) " + " ".join(rest))[2], (4096, 777))

    def test_disk_written_bytes_counts_whole_disks_only(self):
        sysb = self.root / "block"
        for name, sectors in (("nvme0n1", 1000), ("sda", 10), ("loop0", 999), ("zram0", 999), ("ram0", 9)):
            (sysb / name).mkdir(parents=True)
            fields = ["0"] * 6 + [str(sectors)] + ["0"] * 10
            (sysb / name / "stat").write_text(" ".join(fields) + "\n")
        self.assertEqual(procfs.disk_written_bytes(sysb), (1000 + 10) * 512)



    @unittest.skipUnless(os.path.exists("/proc/self/stat"), "needs Linux /proc")
    def test_boot_ticks_is_the_clock_of_process_start_times(self):
        # AIM-5: a process started after the read has a start time at or after it; this one started before it
        own = procfs.parse_stat((Path("/proc") / str(os.getpid()) / "stat").read_text())[1]
        ticks = procfs.boot_ticks()
        child = subprocess.Popen(["sleep", "1"])
        try:
            start = procfs.parse_stat((Path("/proc") / str(child.pid) / "stat").read_text())[1]
        finally:
            child.kill()
            child.wait()
        self.assertLessEqual(own, ticks)
        self.assertGreaterEqual(start, ticks)
        self.assertLess(start - ticks, 100 * os.sysconf("SC_CLK_TCK"))

    @unittest.skipUnless(hasattr(time, "CLOCK_BOOTTIME"), "CLOCK_BOOTTIME is Linux only")
    def test_boot_ticks_rounds_down(self):
        # a process started in the tick that is under way has that tick as its start time
        from unittest import mock
        tck = os.sysconf("SC_CLK_TCK")
        per_tick = 1_000_000_000 // tck
        with mock.patch.object(procfs.time, "clock_gettime_ns", return_value=1235 * per_tick - 1) as clock:
            self.assertEqual(procfs.boot_ticks(), 1234)  # 1 ns short of the next tick is still this tick
        clock.assert_called_once_with(procfs.time.CLOCK_BOOTTIME)  # start times count suspend; MONOTONIC does not

    def test_boot_ticks_is_none_when_the_clock_cannot_be_read(self):
        from unittest import mock
        with mock.patch.object(procfs.time, "clock_gettime_ns", side_effect=OSError("no clock")):
            self.assertIsNone(procfs.boot_ticks())

    def test_still_holds_checks_the_start_time_and_session_id(self):
        make_proc(self.root, 5001, 1, "job", ["job"], 0, {5001: 0}, start=777, sid=5000)
        self.assertTrue(procfs.still_holds(5001, 777, 5000, root=self.root))
        self.assertFalse(procfs.still_holds(5001, 778, 5000, root=self.root))
        self.assertFalse(procfs.still_holds(5001, 777, 4000, root=self.root))
        self.assertFalse(procfs.still_holds(5002, 777, 5000, root=self.root))
        (self.root / "5001" / "stat").write_text("garbage")
        self.assertFalse(procfs.still_holds(5001, 777, 5000, root=self.root))

    def test_still_holds_without_a_session_id_checks_the_start_time_only(self):
        make_proc(self.root, 5001, 1, "job", ["job"], 0, {5001: 0}, start=777, sid=5000)
        self.assertTrue(procfs.still_holds(5001, 777, None, root=self.root))
        self.assertFalse(procfs.still_holds(5001, 778, None, root=self.root))
        self.assertFalse(procfs.still_holds(5002, 777, None, root=self.root))
        (self.root / "5001" / "stat").write_text("garbage")
        self.assertFalse(procfs.still_holds(5001, 777, None, root=self.root))

if __name__ == "__main__":
    unittest.main()
