"""The macOS backend (AIM-23): parsers on every platform, live reads of the real kernel on macOS only."""
import os
import plistlib
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from agent_io_monitor import __main__ as cli
from agent_io_monitor import darwin, notify, procfs
from agent_io_monitor.attribution import Tracker
from tests.helpers import proc, snap, temp_dir

MAC = sys.platform == "darwin"
SENDERS = Path(__file__).resolve().parent.parent / "senders"
MB = 1_000_000


def kinfo(pid, ppid, pgid, sec, usec, comm, stat=2):
    rec = bytearray(darwin.KINFO_SIZE)
    order = sys.byteorder
    rec[darwin.KI_START:darwin.KI_START + 8] = sec.to_bytes(8, order)
    rec[darwin.KI_START + 8:darwin.KI_START + 12] = usec.to_bytes(4, order)
    rec[darwin.KI_STAT] = stat
    rec[darwin.KI_PID:darwin.KI_PID + 4] = pid.to_bytes(4, order)
    rec[darwin.KI_COMM:darwin.KI_COMM + len(comm)] = comm
    rec[darwin.KI_PPID:darwin.KI_PPID + 4] = ppid.to_bytes(4, order)
    rec[darwin.KI_PGID:darwin.KI_PGID + 4] = pgid.to_bytes(4, order)
    return bytes(rec)


def statfs(mount, fstype, local):
    rec = bytearray(darwin.STATFS_SIZE)
    rec[64:68] = (darwin.MNT_LOCAL if local else 0).to_bytes(4, sys.byteorder)
    rec[72:72 + len(fstype)] = fstype
    rec[88:88 + len(mount)] = mount
    return bytes(rec)


class ParseTest(unittest.TestCase):
    @staticmethod
    def procargs(argc, path, args, env=b"TOKEN=secret"):
        area = path + b"\0"
        area += b"\0" * (-len(area) % 8)  # the exec path padded to 8 bytes, as measured (AIM-23 plan)
        return argc.to_bytes(4, sys.byteorder) + area + b"".join(a + b"\0" for a in args) + env + b"\0"

    def test_procargs_gives_the_first_two_arguments_and_never_the_environment(self):
        raw = self.procargs(3, b"/usr/bin/node", [b"node", b"/opt/bin/gemini", b"-p"])
        self.assertEqual(darwin.parse_procargs(raw), ["node", "/opt/bin/gemini"])
        self.assertEqual(darwin.parse_procargs(self.procargs(1, b"/bin/claude", [b"claude"], b"HOME=/x")), ["claude"])
        for n in range(1, 18):  # every length of path against the padding
            path = b"/" + b"p" * (n - 1)
            self.assertEqual(darwin.parse_procargs(self.procargs(2, path, [b"a", b"b"])), ["a", "b"], n)
        self.assertEqual(darwin.parse_procargs(b""), [])
        self.assertEqual(darwin.parse_procargs((2).to_bytes(4, sys.byteorder) + b"/no/end"), [])

    def test_an_empty_argv0_never_reads_the_environment(self):
        env = b"EDITOR=/opt/bin/claude"
        self.assertEqual(darwin.parse_procargs(self.procargs(2, b"/bin/sleep", [b"", b"30"], env)), ["", "30"])
        self.assertEqual(darwin.parse_procargs(self.procargs(1, b"/bin/sleep", [b""], env)), [""])
        self.assertIsNone(procfs.match_agent("sleep", darwin.parse_procargs(
            self.procargs(1, b"/bin/sleep", [b""], env)), ("claude",)))
        # padding that does not hold the rule (not all NUL up to the 8-byte mark; a process that rewrote its argument
        # area): nothing is read, so the environment never is; the process is matched by its name alone
        odd = (2).to_bytes(4, sys.byteorder) + b"/bin/sleep\0x\0" + b"30\0" + env + b"\0"
        self.assertEqual(darwin.parse_procargs(odd), [])
        short = (1).to_bytes(4, sys.byteorder) + b"/bin/sleep\0\0" + env + b"\0"  # reviewer's case: argc 1, empty
        self.assertEqual(darwin.parse_procargs(short), [])

    def test_kinfo_records_give_pid_parent_group_start_name_and_zombie(self):
        raw = kinfo(42, 1, 40, 1_765_800_000, 123_456, b"claude") + kinfo(43, 42, 40, 5, 0, b"zz", stat=darwin.SZOMB)
        self.assertEqual(darwin.parse_kinfo(raw), [(42, 1, 40, 1_765_800_000_123_456, "claude", False),
                                                   (43, 42, 40, 5_000_000, "zz", True)])

    def test_mounts_remote_or_fuse_may_hang_longest_first(self):
        raw = statfs(b"/", b"apfs", True) + statfs(b"/Volumes/nas", b"smbfs", False) + \
            statfs(b"/Volumes/gd", b"macfuse", True) + statfs(b"/System/Volumes/Data/home", b"autofs", False)
        self.assertEqual(darwin.parse_mounts(raw, 4), [("/System/Volumes/Data/home", True), ("/Volumes/nas", True),
                                                       ("/Volumes/gd", True), ("/", False)])
        self.assertEqual(darwin.parse_mounts(raw[:100], 1), [])  # a torn record is not read
        other = statfs(b"/Volumes/x", b"weirdfs", False) + statfs(b"/Volumes/y", b"weirdfs", True)
        self.assertEqual(darwin.parse_mounts(other, 2), [("/Volumes/x", True), ("/Volumes/y", False)])  # MNT_LOCAL

    def test_ioreg_sums_physical_disks_and_leaves_out_disk_images(self):
        def dev(interconnect, written):
            child = {"IOObjectClass": "IOBlockStorageDriver"}
            if written is not None:
                child["Statistics"] = {"Bytes (Write)": written, "Bytes (Read)": 1}
            return {"Protocol Characteristics": {"Physical Interconnect": interconnect},
                    "IORegistryEntryChildren": [child]}
        raw = plistlib.dumps([dev("Apple Fabric", 5_000), dev("USB", 700), dev("Virtual Interface", 9_999_999),
                              dev("Secure Digital", None)])
        self.assertEqual(darwin.parse_ioreg(raw), 5_700)

    def test_a_failed_ioreg_keeps_the_last_value_instead_of_a_burst(self):
        good = subprocess.CompletedProcess([], 0, plistlib.dumps([{"IORegistryEntryChildren": [
            {"Statistics": {"Bytes (Write)": 123}}]}]), b"")
        with mock.patch.object(darwin, "_last_disk", 0):
            self.assertEqual(darwin.disk_written_bytes(run=lambda *a, **k: good), 123)
            self.assertEqual(darwin.disk_written_bytes(run=lambda *a, **k: subprocess.CompletedProcess([], 1, b"",
                                                                                                        b"")), 123)

            def boom(*a, **k):
                raise subprocess.TimeoutExpired("ioreg", 10)
            self.assertEqual(darwin.disk_written_bytes(run=boom), 123)
            self.assertEqual(darwin.disk_written_bytes(run=lambda *a, **k: subprocess.CompletedProcess(
                [], 0, b"not a plist", b"")), 123)
            bad_xml = plistlib.dumps(["x"]).replace(b"<string>x</string>", b"<string>a\x01b</string>")
            for odd in (bad_xml, plistlib.dumps({"a": 1}), plistlib.dumps(7)):  # ExpatError, then not a list
                self.assertEqual(darwin.disk_written_bytes(run=lambda *a, **k: subprocess.CompletedProcess(
                    [], 0, odd, b"")), 123)
        with mock.patch.object(darwin, "_last_disk", None):  # no good read yet: unknown, never 0
            self.assertIsNone(darwin.disk_written_bytes(run=boom))

    def test_an_unknown_disk_total_logs_0_and_the_next_is_measured_from_the_last_known(self):
        import json
        from agent_io_monitor.service import Monitor
        from agent_io_monitor.store import Store
        d = temp_dir(self)
        disks = iter([None, 100, None, 150])
        m = Monitor(Store(d), snapshot_fn=lambda: snap(proc(5, 1, comm="codex", agent=True)),
                    disk_fn=lambda: next(disks), send_fn=lambda t: (True, None), files_fn=lambda pid: [],
                    boot_fn=lambda: None)
        with mock.patch("agent_io_monitor.service.log"):
            for i in range(4):
                m.step(1_765_800_000.0 + 60 * i)
        rows = [json.loads(x) for x in next(d.glob("samples-*.jsonl")).read_text().splitlines()]
        self.assertEqual([r["disk"] for r in rows], [0, 0, 50])

    def test_an_alert_lists_files_through_the_rank_function_given(self):
        from agent_io_monitor.service import Monitor
        from agent_io_monitor.store import Store
        sent, ranked = [], []
        n = iter(range(1, 100))

        def snapshot():
            return snap(proc(5, 1, next(n) * 100 * MB, comm="codex", agent=True))

        def rank(offsets):
            ranked.append(dict(offsets))
            return ["/ranked/first.log"]
        m = Monitor(Store(temp_dir(self)), snapshot_fn=snapshot, disk_fn=lambda: 0,
                    send_fn=lambda text: (sent.append(text), (True, None))[1], files_fn=lambda pid: [("/raw.log", 9)],
                    boot_fn=lambda: None, rank_fn=rank, limits={"threshold_bph": 1, "window_s": 60})
        with mock.patch("agent_io_monitor.service.log"):
            for i in range(4):
                m.step(1_765_800_000.0 + 60 * i)
        self.assertEqual(ranked[0], {"/raw.log": 9})
        self.assertIn("/ranked/first.log", sent[0])

    def test_last_pid_is_the_pid_of_a_process_started_now(self):
        reaped = []
        with mock.patch.object(darwin.os, "waitpid", side_effect=lambda pid, _: reaped.append(pid)):
            self.assertEqual(darwin.last_pid(spawn=lambda *a: 4242), 4242)
        self.assertEqual(reaped, [4242])

        def fail(*a):
            raise OSError("no")
        self.assertIsNone(darwin.last_pid(spawn=fail))

    def test_python_scripts_run_by_the_macos_python_app_are_matched(self):
        argv = ["/Library/Frameworks/Python.framework/Versions/3.15/Resources/Python.app/Contents/MacOS/Python",
                "/opt/bin/hermes"]
        self.assertEqual(procfs.match_agent("Python", darwin.matchable(argv), ("hermes",)), "hermes")
        self.assertIsNone(procfs.match_agent("Python", darwin.matchable(argv[:1] + ["server.py"]), ("hermes",)))
        self.assertIsNone(procfs.match_agent("Python", argv, ("hermes",)))  # Linux matching unchanged
        self.assertEqual(darwin.matchable(["/Applications/Claude.app/Contents/MacOS/Claude", "x"]),
                         ["/Applications/Claude.app/Contents/MacOS/Claude", "x"])  # only the Python app

    def test_the_longer_name_is_taken_only_from_the_same_process(self):
        info = mock.Mock(name="info")
        info.name = b"claude"
        e = (42, 1, 42, 1_000, "sleep", False)
        with mock.patch.object(darwin.os, "getsid", return_value=42), \
                mock.patch.object(darwin, "bsdinfo", return_value=info), \
                mock.patch.object(darwin, "start_of", return_value=2_000), \
                mock.patch.object(darwin, "argv_head", return_value=[]), \
                mock.patch.object(darwin, "written", return_value=0), \
                mock.patch.object(darwin, "cwd_of", return_value="/"), \
                mock.patch.object(darwin, "entry", return_value=e):
            p = darwin.read_proc(e, ("claude",))
        self.assertEqual((p.comm, p.agent), ("sleep", None))  # another process's name (pid reused) is not used

    def test_mounts_are_read_without_waiting_on_a_hung_mount(self):
        flags = []

        class Lib:
            def __getitem__(self, name):
                def getfsstat(buf, size, flag):
                    flags.append(flag)
                    return 0
                return getfsstat
        with mock.patch.object(darwin, "lib", return_value=Lib()):
            self.assertEqual(darwin.mount_points(), [])
        self.assertEqual(flags, [2])  # MNT_NOWAIT: the kernel's cached figures, never asks a mount

    def test_a_pid_handed_to_another_process_while_read_is_skipped(self):
        e = (42, 1, 42, 1_000, "claude", False)
        with mock.patch.object(darwin.os, "getsid", return_value=42), \
                mock.patch.object(darwin, "bsdinfo", return_value=None), \
                mock.patch.object(darwin, "argv_head", return_value=["claude"]), \
                mock.patch.object(darwin, "written", return_value=5), \
                mock.patch.object(darwin, "cwd_of", return_value="/w"):
            with mock.patch.object(darwin, "entry", return_value=(42, 1, 42, 2_000, "bash", False)):
                self.assertIsNone(darwin.read_proc(e, ("claude",)))
            with mock.patch.object(darwin, "entry", return_value=None):
                self.assertIsNone(darwin.read_proc(e, ("claude",)))
            with mock.patch.object(darwin, "entry", return_value=e):
                p = darwin.read_proc(e, ("claude",))
            self.assertEqual((p.agent, p.threads, p.sid, p.start), ("claude", ((42, 5),), 42, 1_000))
            with mock.patch.object(darwin, "_kinfo", side_effect=procfs.SnapshotError(12, "ENOMEM")):
                with self.assertRaises(procfs.SnapshotError):  # a failed re-read skips the sample, never "gone"
                    darwin.read_proc(e, ("claude",))
                self.assertFalse(darwin.still_holds(42, 1_000, None))

    def test_a_process_getsid_refuses_is_gone_a_real_failure_skips_the_sample(self):
        import errno
        e = (42, 1, 42, 1_000, "claude", True)
        with mock.patch.object(darwin.os, "getsid", side_effect=OSError(errno.ESRCH, "no such process")):
            self.assertIsNone(darwin.read_proc(e, ("claude",)))  # a zombie: never listed, never a skipped sample
        with mock.patch.object(darwin.os, "getsid", side_effect=OSError(errno.EIO, "io")):
            with self.assertRaises(procfs.SnapshotError):
                darwin.read_proc(e, ("claude",))

    def test_the_counter_is_the_logical_writes_of_rusage_v4(self):
        calls = []

        class Lib:
            def proc_pid_rusage(self, pid, flavor, buf):
                calls.append(flavor)
                raw = bytearray(darwin.RUSAGE_V4_SIZE)
                raw[darwin.RU_DISKIO_WRITTEN:darwin.RU_DISKIO_WRITTEN + 8] = (111).to_bytes(8, sys.byteorder)
                raw[darwin.RU_LOGICAL_WRITES:darwin.RU_LOGICAL_WRITES + 8] = (222).to_bytes(8, sys.byteorder)
                ctypes.memmove(buf, bytes(raw), len(raw))
                return 0
        import ctypes
        with mock.patch.object(darwin, "lib", return_value=Lib()):
            self.assertEqual(darwin.written(7), 222)
        self.assertEqual(calls, [darwin.RUSAGE_INFO_V4])

    def test_rank_files_uses_the_macos_mount_table(self):
        with mock.patch.object(procfs, "rank_files", return_value=["/a"]) as ranked:
            self.assertEqual(darwin.rank_files({"/a": 1}), ["/a"])
        self.assertIs(ranked.call_args.kwargs["mounts"], darwin.mount_points)


class KernelAnswerTest(unittest.TestCase):
    """Final review of run 3, issue 2: how each libproc and sysctl answer is read, with a fake libSystem."""

    def test_a_table_that_grew_past_the_margin_is_asked_again(self):
        import ctypes
        import errno
        raw = kinfo(42, 1, 42, 5, 0, b"claude")

        class Lib:
            reads = 0

            def sysctl(self, mib, n, buf, size, new, newlen):
                if buf is None:
                    size._obj.value = len(raw)
                    return 0
                Lib.reads += 1
                if Lib.reads == 1:
                    ctypes.set_errno(errno.ENOMEM)
                    return -1
                ctypes.memmove(buf, raw, len(raw))
                size._obj.value = len(raw)
                return 0
        with mock.patch.object(darwin, "lib", return_value=Lib()):
            self.assertEqual(darwin._kinfo([1, 14, 0, 0]), raw)
        self.assertEqual(Lib.reads, 2)

        class Failing(Lib):
            calls = 0

            def sysctl(self, mib, n, buf, size, new, newlen):
                Failing.calls += 1
                if buf is None:
                    size._obj.value = len(raw)
                    return 0
                ctypes.set_errno(errno.EPERM)  # not EIO, the fallback when errno is 0
                return -1
        with mock.patch.object(darwin, "lib", return_value=Failing()), \
                self.assertRaises(procfs.SnapshotError) as caught:
            darwin._kinfo([1, 14, 0, 0])
        self.assertEqual((caught.exception.errno, Failing.calls), (errno.EPERM, 2))  # a real error: at once, its own

    def test_an_entry_for_another_pid_counts_as_gone(self):
        with mock.patch.object(darwin, "_kinfo", return_value=kinfo(43, 1, 43, 5, 0, b"bash")):
            self.assertIsNone(darwin.entry(42))
        with mock.patch.object(darwin, "_kinfo", return_value=kinfo(42, 1, 42, 5, 0, b"claude")):
            self.assertEqual(darwin.entry(42), (42, 1, 42, 5_000_000, "claude", False))

    def test_bsdinfo_and_written_raise_on_a_real_failure_and_give_none_for_gone_or_hidden(self):
        import ctypes
        import errno

        class Lib:
            code = 0

            def proc_pidinfo(self, *a):
                ctypes.set_errno(Lib.code)
                return 0

            def proc_pid_rusage(self, *a):
                ctypes.set_errno(Lib.code)
                return -1
        with mock.patch.object(darwin, "lib", return_value=Lib()):
            for code in (errno.ESRCH, errno.EPERM, 0):
                Lib.code = code
                self.assertIsNone(darwin.bsdinfo(7))
                self.assertIsNone(darwin.written(7))
            Lib.code = errno.EIO
            with self.assertRaises(procfs.SnapshotError):
                darwin.bsdinfo(7)
            with self.assertRaises(procfs.SnapshotError):
                darwin.written(7)

    def test_open_files_keep_the_largest_offset_of_each_path_written_regular_files_only(self):
        import ctypes
        # /w/log open three times: neither the first offset listed (100) nor the last (300) is the one kept
        files = {3: (b"/w/log", 100, darwin.FWRITE), 4: (b"/w/log", 900, darwin.FWRITE), 10: (b"/w/log", 300, 3),
                 5: (b"/w/b", 50, 3),
                 6: (b"/dev/ttys001", 10**6, darwin.FWRITE), 7: (b"/w/read-only", 10**6, 1),
                 8: (b"relative", 10**6, darwin.FWRITE)}
        fds = [(fd, darwin.PROX_FDTYPE_VNODE) for fd in files] + [(9, 2)]  # fd 9: a socket

        class Lib:
            def proc_pidinfo(self, pid, flavor, arg, buf, size):
                n = len(fds) * ctypes.sizeof(darwin.FdInfo)
                if buf is None:
                    return n
                for i, (fd, kind) in enumerate(fds):
                    buf[i].fd, buf[i].fdtype = fd, kind
                return n

            def proc_pidfdinfo(self, pid, fd, flavor, buf, size):
                path, pos, flags = files[fd]
                raw = bytearray(size)
                raw[0:4] = flags.to_bytes(4, sys.byteorder)
                raw[8:16] = pos.to_bytes(8, sys.byteorder, signed=True)
                at = darwin.FILEINFO_SIZE + darwin.VNODE_INFO_SIZE
                raw[at:at + len(path)] = path
                ctypes.memmove(buf, bytes(raw), size)
                return size
        with mock.patch.object(darwin, "lib", return_value=Lib()):
            self.assertEqual(darwin._writable_files(7), [("/w/log", 900), ("/w/b", 50)])

    def test_any_fuse_file_system_may_hang(self):
        self.assertEqual(darwin.parse_mounts(statfs(b"/Volumes/s", b"fuse_sshfs", True), 1), [("/Volumes/s", True)])

    def test_ioreg_output_is_read_only_when_ioreg_succeeded(self):
        def answer(code, written):
            return subprocess.CompletedProcess([], code, plistlib.dumps([{"IORegistryEntryChildren": [
                {"Statistics": {"Bytes (Write)": written}}]}]), b"")
        with mock.patch.object(darwin, "_last_disk", None):
            self.assertEqual(darwin.disk_written_bytes(run=lambda *a, **k: answer(0, 123)), 123)
            self.assertEqual(darwin.disk_written_bytes(run=lambda *a, **k: answer(1, 999)), 123)


class SenderTest(unittest.TestCase):
    def test_osascript_is_the_desktop_popup_on_macos(self):
        def found(name):
            return "/usr/bin/osascript" if name == "osascript" else None
        path, why = notify.resolve_sender(env={}, home=temp_dir(self), which=found, platform="darwin")
        self.assertEqual((path, why), (str(notify.BUNDLED / "aim-desktop-send"), "desktop popup (osascript found)"))
        path, why = notify.resolve_sender(env={}, home=temp_dir(self), which=lambda n: None, platform="darwin")
        self.assertEqual((path, why), (None, "no AIM_SEND, no cos-tg-send, no osascript"))
        path, _ = notify.resolve_sender(env={}, home=temp_dir(self), which=found, platform="linux")
        self.assertIsNone(path)  # osascript counts on macOS only

    def test_osascript_comes_before_a_homebrew_notify_send_on_macos(self):
        """Final review of run 3, issue 1: Homebrew's libnotify puts notify-send on a Mac's PATH, with no D-Bus to
        show it; doctor and test-alert must name the sender the launchd agent (no Homebrew on its PATH) uses."""
        def both(name):
            return {"osascript": "/usr/bin/osascript", "notify-send": "/opt/homebrew/bin/notify-send"}.get(name)
        _, why = notify.resolve_sender(env={}, home=temp_dir(self), which=both, platform="darwin")
        self.assertEqual(why, "desktop popup (osascript found)")
        _, why = notify.resolve_sender(env={}, home=temp_dir(self), which=both, platform="linux")
        self.assertEqual(why, "desktop popup (notify-send found)")
        _, why = notify.resolve_sender(env={}, home=temp_dir(self),
                                       which=lambda n: "/opt/homebrew/bin/notify-send" if n == "notify-send" else None,
                                       platform="darwin")
        self.assertEqual(why, "desktop popup (notify-send found)")  # a Mac without osascript keeps notify-send
        import io
        mod = self.load_sender()
        ran = []

        def run(cmd, **kw):
            ran.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        for platform, tool in (("darwin", "/usr/bin/osascript"), ("linux", "/opt/homebrew/bin/notify-send")):
            self.assertEqual(mod.main(["-"], stdin=io.StringIO("x"), stderr=io.StringIO(), run=run, which=both,
                                      platform=platform), 0)
            self.assertEqual(ran[-1][0], tool)

    def load_sender(self):
        import importlib.machinery
        import importlib.util
        loader = importlib.machinery.SourceFileLoader("aim_desktop_send", str(SENDERS / "aim-desktop-send"))
        spec = importlib.util.spec_from_loader("aim_desktop_send", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        return mod

    def test_desktop_sender_passes_the_text_as_an_argument_never_as_script(self):
        import io
        mod = self.load_sender()
        ran = []

        def run(cmd, **kw):
            ran.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        text = 'x" & (do shell script "touch /tmp/owned") & "'
        rc = mod.main(["-"], stdin=io.StringIO(text), stderr=io.StringIO(), run=run,
                      which=lambda n: "/usr/bin/osascript" if n == "osascript" else None, platform="darwin")
        self.assertEqual(rc, 0)
        cmd = ran[0]
        self.assertEqual(cmd[-2:], ["agent-io-monitor", text])
        self.assertFalse(any(text in part for part in cmd[:-1]))  # nowhere in the script itself
        err = io.StringIO()
        rc = mod.main(["-"], stdin=io.StringIO("x"), stderr=err, run=run, which=lambda n: None, platform="darwin")
        self.assertEqual((rc, err.getvalue().strip()), (1, "neither notify-send nor osascript found"))

    def test_desktop_sender_cuts_long_text_and_uses_osascript_on_macos_only(self):
        import io
        mod = self.load_sender()
        ran = []

        def run(cmd, **kw):
            ran.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        def only_osascript(name):
            return "/usr/bin/osascript" if name == "osascript" else None
        self.assertEqual(mod.main(["-"], stdin=io.StringIO("y" * 5000), stderr=io.StringIO(), run=run,
                                  which=only_osascript, platform="darwin"), 0)
        self.assertEqual(len(ran[0][-1]), mod.CAP)
        err = io.StringIO()
        self.assertEqual(mod.main(["-"], stdin=io.StringIO("x"), stderr=err, run=run, which=only_osascript,
                                  platform="linux"), 1)
        self.assertEqual(len(ran), 1)  # off macOS, osascript is never run
        self.assertIn("notify-send not found", err.getvalue())

    def test_desktop_sender_reports_an_osascript_failure(self):
        import io
        mod = self.load_sender()
        err = io.StringIO()
        rc = mod.main(["-"], stdin=io.StringIO("x"), stderr=err,
                      run=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", "execution error"),
                      which=lambda n: "/usr/bin/osascript" if n == "osascript" else None, platform="darwin")
        self.assertEqual((rc, err.getvalue().strip()), (1, "osascript failed: exit 1: execution error"))


class MacDoctorTest(unittest.TestCase):
    CHECKS = ["write counters", "state folder", "sender", "config files", "service", "agents", "drive"]

    def rows(self, launchctl, counters=(True, "readable")):
        tmp = temp_dir(self)
        sender = tmp / "s"
        sender.write_text("#!/bin/sh\n")
        sender.chmod(0o755)
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            if isinstance(launchctl, BaseException):
                raise launchctl
            return subprocess.CompletedProcess(cmd, launchctl[1], launchctl[0], "")
        with mock.patch.object(cli.smart, "doctor_row", return_value=("OK", "drive", "disk0")):  # AIM-28: never read here
            rows = cli.doctor(env={"AIM_STATE": str(tmp / "st"), "AIM_SEND": str(sender)}, home=tmp / "h",
                              which=lambda n: None, run=run,
                              snapshot_fn=lambda: snap(proc(5, 1, comm="codex", agent=True)),
                              platform="darwin", counters_fn=lambda: counters, uid=501)
        self.assertEqual([r[1] for r in rows], self.CHECKS)
        if calls:
            self.assertEqual(calls, [["launchctl", "print", f"gui/501/{darwin.LAUNCHD_LABEL}"]])
        return {check: (level, detail) for level, check, detail in rows}

    def test_running_agent_is_ok_and_no_aslr_row(self):
        r = self.rows(("gui/501/x = {\n\tstate = running\n\tpid = 7\n}\n", 0))
        self.assertEqual(r["service"], ("OK", "running (launchd)"))
        self.assertEqual(r["write counters"], ("OK", "readable"))
        self.assertEqual(r["agents"], ("OK", "codex ×1"))

    def test_not_loaded_other_state_or_no_launchctl_warn(self):
        self.assertEqual(self.rows(("", 113))["service"][0], "WARN")
        self.assertIn("install-macos.sh", self.rows(("", 113))["service"][1])
        level, detail = self.rows(("\tstate = not running\n", 0))["service"]
        self.assertEqual(level, "WARN")
        self.assertIn("not running", detail)
        self.assertEqual(self.rows(FileNotFoundError("launchctl"))["service"],
                         ("WARN", "launchctl not reachable"))

    def test_doctor_lists_with_the_darwin_backend_by_default(self):
        tmp = temp_dir(self)
        with mock.patch.object(darwin, "snapshot", return_value=snap(proc(5, 1, comm="gemini", agent=True))) as mac, \
                mock.patch.object(procfs, "snapshot", side_effect=AssertionError("Linux listing on macOS")), \
                mock.patch.object(cli.smart, "doctor_row", return_value=("OK", "drive", "disk0")):  # never read here
            rows = cli.doctor(env={"AIM_STATE": str(tmp / "st"), "AIM_AGENTS": "gemini"}, home=tmp, which=lambda n: None,
                              run=lambda *a, **k: subprocess.CompletedProcess(a, 113, "", ""), platform="darwin",
                              counters_fn=lambda: (True, "ok"), uid=501)
        self.assertEqual(mac.call_args.args, (("gemini",),))
        self.assertIn(("OK", "agents", "gemini ×1"), rows)

    def test_once_on_macos_reads_the_macos_disk_total(self):
        import io
        from argparse import Namespace
        totals = iter([1_000, 6_000_000])
        out = io.StringIO()
        with mock.patch.object(cli, "on_mac", return_value=True), mock.patch.object(cli.time, "sleep"), \
                mock.patch.object(darwin, "snapshot", return_value={}), \
                mock.patch.object(darwin, "disk_written_bytes", side_effect=lambda: next(totals)), \
                mock.patch.object(procfs, "disk_written_bytes", side_effect=AssertionError("Linux disk on macOS")), \
                mock.patch("sys.stdout", out):
            self.assertEqual(cli.cmd_once(Namespace(seconds=1)), 0)
        self.assertIn("whole disk 6 MB", out.getvalue())

    def test_once_with_an_unknown_disk_total_shows_0_and_exits_0(self):
        import io
        from argparse import Namespace
        for first, second in ((None, 6_000_000), (1_000, None)):
            with self.subTest(first=first, second=second):
                totals = iter([first, second])
                out = io.StringIO()
                with mock.patch.object(cli, "on_mac", return_value=True), mock.patch.object(cli.time, "sleep"), \
                        mock.patch.object(darwin, "snapshot", return_value={}), \
                        mock.patch.object(darwin, "disk_written_bytes", side_effect=lambda: next(totals)), \
                        mock.patch("sys.stdout", out):
                    self.assertEqual(cli.cmd_once(Namespace(seconds=1)), 0)
                self.assertIn("whole disk 0 MB", out.getvalue())

    def test_unreadable_counter_fails(self):
        self.assertEqual(self.rows(("", 113), counters=(False, "refused"))["write counters"], ("FAIL", "refused"))


class BoundedTest(unittest.TestCase):
    """Run 3, owner decision 2026-12-21: the folder and open-file reads stat each vnode on its own file system, so a
    read caught in a hung network mount is given up after a deadline and its process is not read again."""

    def setUp(self):
        self.release = threading.Event()
        self.addCleanup(self.release.set)  # lets the left-behind worker go at the end of the test
        self.b = darwin.Bounded(seconds=0.05)

    def hang(self, arg):
        self.release.wait(5)  # long past the deadline; a missing deadline fails the test instead of hanging it
        return "late"

    def test_a_read_in_time_gives_its_value_and_an_error_is_raised_in_the_caller(self):
        self.assertEqual(self.b.call((1, 10), lambda pid: f"/work/{pid}", 1, "?"), "/work/1")

        def boom(pid):
            raise ValueError("bad")
        with self.assertRaises(ValueError):
            self.b.call((1, 10), boom, 1, "?")
        self.assertEqual(self.b.stuck, set())

    def test_a_read_past_the_deadline_gives_the_default_and_its_process_is_never_read_again(self):
        t0 = time.monotonic()
        self.assertEqual(self.b.call((7, 70), self.hang, 7, "?"), "?")
        self.assertLess(time.monotonic() - t0, 2)
        self.assertEqual(self.b.stuck, {(7, 70)})
        calls = []
        self.assertEqual(self.b.call((7, 70), lambda pid: calls.append(pid) or "/x", 7, "?"), "?")
        self.assertEqual(calls, [])  # skipped: never handed to a worker
        # another process is still read, by a new worker (the old one is still caught)
        self.assertEqual(self.b.call((8, 80), lambda pid: "/y", 8, "?"), "/y")
        # the same pid in a later process (another start) is read again
        self.assertEqual(self.b.call((7, 71), lambda pid: "/z", 7, "?"), "/z")

    def test_a_worker_given_up_ends_once_its_read_returns(self):
        """Run 3 review, issue 1: a mount that stalls and recovers leaves no thread behind."""
        earlier = set(threading.enumerate())  # another test's freed worker may still be ending: not counted

        def workers():
            return sum(t.name == "aim-libproc" and t not in earlier for t in threading.enumerate())
        b = darwin.Bounded(seconds=0.05)
        before = workers()
        for pid in range(5):
            self.assertEqual(b.call((pid, 1), lambda arg: time.sleep(0.2) or "late", pid, "?"), "?")
        deadline = time.monotonic() + 5
        while workers() > before and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(workers(), before)
        self.assertEqual(b.call((9, 1), lambda arg: "/now", 9, "?"), "/now")  # a new worker serves the next read

    def test_forget_keeps_only_listed_processes(self):
        self.b.call((7, 70), self.hang, 7, "?")
        self.b.call((9, 90), self.hang, 9, "?")
        self.b.forget([(9, 90), (5, 50)])
        self.assertEqual(self.b.stuck, {(9, 90)})

    def test_a_worker_caught_for_good_never_stops_the_program_exiting(self):
        code = ("import threading, time\n"
                "from agent_io_monitor import darwin\n"
                "b = darwin.Bounded(seconds=0.05)\n"
                "print(b.call((1, 1), lambda pid: threading.Event().wait(), 1, '?'), flush=True)\n")
        root = Path(__file__).resolve().parent.parent
        t0 = time.monotonic()
        p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=root, timeout=30)
        self.assertEqual((p.returncode, p.stdout.strip()), (0, "?"), p.stderr)
        self.assertLess(time.monotonic() - t0, 20)


@unittest.skipUnless(MAC, "reads the real macOS kernel")
class LiveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = temp_dir(self)

    def child(self, code, **kw):
        p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, **kw)
        self.addCleanup(self.stop, p)
        return p

    @staticmethod
    def stop(p):
        p.kill()
        p.wait()
        for stream in (p.stdin, p.stdout):
            if stream is not None:
                stream.close()

    def wait_line(self, p):
        line = p.stdout.readline().decode().strip()
        self.assertTrue(line, "the child exited early")
        return line

    def test_snapshot_lists_every_users_processes_with_ids_start_and_folder(self):
        s = darwin.snapshot()
        me = next(p for p in s.values() if p.pid == os.getpid())
        self.assertEqual((me.ppid, me.pgid, me.sid, me.cwd), (os.getppid(), os.getpgid(0), os.getsid(0), os.getcwd()))
        self.assertLess(abs(me.start / 1e6 - time.time()), 24 * 3600)
        self.assertEqual(me.image, ())
        self.assertIsNotNone(me.threads[0][1])
        launchd = next(p for p in s.values() if p.pid == 1)  # root's: listed, its counter hidden
        self.assertEqual((launchd.ppid, launchd.threads), (0, ((1, None),)))
        self.assertNotIn(0, {p.pid for p in s.values()})

    def test_counter_counts_buffered_writes_never_a_reaped_childs_and_survives_exec(self):
        path = self.tmp / "w.bin"
        code = (f"import os, subprocess, sys\n"
                f"f = open({str(path)!r}, 'wb'); f.write(b'x' * 3_000_000); f.close()\n"  # buffered, no fsync
                f"subprocess.run([sys.executable, '-c', \"open({str(path) + '2'!r}, 'wb').write(b'y' * 5_000_000)\"])\n"
                f"print('ready', flush=True); sys.stdin.readline()\n"
                f"os.execv('/bin/sleep', ['sleep', '30'])\n")
        p = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(self.stop, p)
        self.wait_line(p)
        before = darwin.written(p.pid)
        self.assertGreaterEqual(before, 3_000_000)  # its own buffered write, at once
        self.assertLess(before, 3_000_000 + 4_000_000)  # not the 5 MB its reaped child wrote
        p.stdin.write(b"go\n")
        p.stdin.flush()
        info = None
        for _ in range(50):
            info = darwin.bsdinfo(p.pid)
            if info is not None and info.comm == b"sleep":
                break
            time.sleep(0.1)
        self.assertEqual(info.comm, b"sleep")  # the exec happened
        self.assertGreaterEqual(darwin.written(p.pid), before)  # exec keeps the counter: no new baseline needed

    def test_an_agent_that_execs_keeps_its_session_and_is_not_counted_again(self):
        first, second = self.tmp / "a" / "claude", self.tmp / "b" / "claude"
        for f in (first, second):
            f.parent.mkdir()
        second.write_text("import sys\nprint('again', flush=True)\nsys.stdin.readline()\n")
        first.write_text(f"import os, sys\nopen({str(self.tmp / 'x.bin')!r}, 'wb').write(b'x' * 3_000_000)\n"
                         "print('wrote', flush=True)\nsys.stdin.readline()\n"
                         f"os.execv(sys.executable, [sys.executable, {str(second)!r}])\n")
        p = subprocess.Popen([sys.executable, str(first)], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(self.stop, p)
        self.assertEqual(self.wait_line(p), "wrote")
        t = Tracker()
        t.update(darwin.snapshot(("claude",)))
        p.stdin.write(b"go\n")
        p.stdin.flush()
        self.assertEqual(self.wait_line(p), "again")
        deltas = t.update(darwin.snapshot(("claude",)))
        key = next(k for k in deltas if k[1] == p.pid)
        self.assertLess(deltas[key].self_bytes, 1_000_000)  # the 3 MB from before the exec is not counted again

    def test_steady_writes_into_files_kept_open_are_counted(self):
        # AIM-23 round 2: ri_diskio_byteswritten read 0 for this (the kernel flushes such files later, charged to no
        # one); a leaking log is exactly this pattern
        script = self.tmp / "claude"
        script.write_text("import sys, time\n"
                          f"fs = [open({str(self.tmp)!r} + '/log%d' % i, 'wb') for i in range(20)]\n"
                          "print('up', flush=True)\n"
                          "for _ in range(10):\n"
                          "    for f in fs:\n"
                          "        f.write(b'x' * 20_000); f.flush()\n"
                          "    time.sleep(0.1)\n"
                          "print('done', flush=True)\nsys.stdin.readline()\n")
        p = subprocess.Popen([sys.executable, str(script)], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(self.stop, p)
        self.wait_line(p)
        t = Tracker()
        t.update(darwin.snapshot(("claude",)))
        self.assertEqual(self.wait_line(p), "done")
        deltas = t.update(darwin.snapshot(("claude",)))
        key = next(k for k in deltas if k[1] == p.pid)
        self.assertGreaterEqual(deltas[key].self_bytes, 3_600_000)  # 4 MB written, kept open, never synced

    def test_written_is_none_for_a_gone_or_another_users_process(self):
        self.assertIsNone(darwin.written(999_999))
        self.assertIsNone(darwin.written(1))
        self.assertIsNotNone(darwin.written(os.getpid()))

    def test_tracker_gives_an_agent_its_childs_writes(self):
        worker = self.tmp / "worker.py"
        worker.write_text("import sys\nsys.stdin.readline()\n"
                          f"open({str(self.tmp / 'c.bin')!r}, 'wb').write(b'z' * 4_000_000)\n"
                          "print('done', flush=True)\nsys.stdin.readline()\n")
        script = self.tmp / "claude"  # an agent run by python: matched by its script's name, as gemini under node
        script.write_text("import subprocess, sys\n"
                          f"c = subprocess.Popen([sys.executable, {str(worker)!r}])\n"
                          "print('up', flush=True)\nc.wait()\n")
        p = subprocess.Popen([sys.executable, str(script)], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(self.stop, p)
        self.wait_line(p)
        t = Tracker()
        t.update(darwin.snapshot(("claude",)))
        p.stdin.write(b"go\n")
        p.stdin.flush()
        self.assertEqual(self.wait_line(p), "done")
        deltas = t.update(darwin.snapshot(("claude",)))
        key = next(k for k in deltas if k[1] == p.pid)
        self.assertEqual(key[0], "claude")
        self.assertGreaterEqual(deltas[key].children_bytes, 4_000_000)
        self.assertLess(deltas[key].self_bytes, 1_000_000)
        self.assertEqual(t.session_info(key).cwd, os.getcwd())

    def test_open_files_for_writing_with_their_offsets(self):
        path, other = self.tmp / "open.log", self.tmp / "read-only.txt"
        other.write_bytes(b"r" * 9000)
        p = self.child(f"f = open({str(path)!r}, 'wb'); f.write(b'a' * 7000); f.flush(); "
                       f"r = open({str(path)!r}, 'rb'); o = open({str(other)!r}, 'rb'); o.read(); "
                       f"print('x', flush=True); import time; time.sleep(30)")
        self.wait_line(p)
        files = dict(darwin.writable_files(p.pid))
        self.assertEqual(files.get(os.path.realpath(path)), 7000)  # the read-only second handle adds nothing
        self.assertNotIn(os.path.realpath(other), files)  # open for reading only: never listed
        self.assertEqual(darwin.writable_files(999_999), [])
        with open("/dev/null", "wb") as dev:  # a device open for writing (as every shell's 2>/dev/null): left out
            dev.write(b"x" * 100)
            self.assertNotIn("/dev/null", dict(darwin.writable_files(os.getpid())))

    def test_a_process_caught_in_a_hung_mount_is_given_up_and_the_sample_goes_on(self):
        """Run 3 (MAJOR 1): the folder and open-file reads stand in for a call caught in the kernel."""
        release = threading.Event()
        self.addCleanup(release.set)

        real_cwd, real_files, me_pid = darwin.cwd_of, darwin._writable_files, os.getpid()

        calls: dict[str, int] = {}

        def caught(real, kind="cwd"):
            def read(pid):
                if pid != me_pid:
                    return real(pid)
                calls[kind] = calls.get(kind, 0) + 1
                release.wait(5)  # only this process sits in the "hung mount"
                return real(pid)
            return read
        b = darwin.Bounded(seconds=0.2)
        with mock.patch.object(darwin, "BOUNDED", b), mock.patch.object(darwin, "cwd_of", caught(real_cwd)), \
                mock.patch.object(darwin, "_writable_files", caught(real_files, "files")):
            t0 = time.monotonic()
            s = darwin.snapshot()
            self.assertLess(time.monotonic() - t0, 4)  # one deadline, not one per process or a hang
            me = next(p for p in s.values() if p.pid == me_pid)
            self.assertEqual(me.cwd, "?")
            parent = next(p for p in s.values() if p.pid == os.getppid())
            self.assertNotEqual(parent.cwd, "?")  # every other process is still read
            self.assertEqual(calls, {"cwd": 1})
            b.stuck.add((999_999, 1))  # a process no longer listed
            t0 = time.monotonic()
            again = darwin.snapshot()  # the next sample: never read again, so no second deadline
            self.assertLess(time.monotonic() - t0, 0.2 + 1)
            self.assertEqual(calls, {"cwd": 1})
            self.assertEqual(next(p for p in again.values() if p.pid == me_pid).cwd, "?")
            self.assertIn((me_pid, me.start), b.stuck)
            self.assertNotIn((999_999, 1), b.stuck)  # forgotten once no longer listed
            t0 = time.monotonic()
            self.assertEqual(darwin.writable_files(os.getpid()), [])  # stuck: not read again
            self.assertLess(time.monotonic() - t0, 0.2)
            self.assertEqual(calls, {"cwd": 1})
        held = self.tmp / "held.log"
        with open(held, "wb") as f:
            f.write(b"x" * 5000)
            f.flush()
            self.assertIn(os.path.realpath(held), dict(real_files(me_pid)))  # read in time, it is listed
            with mock.patch.object(darwin, "BOUNDED", darwin.Bounded(seconds=0.2)), \
                    mock.patch.object(darwin, "_writable_files", caught(real_files, "files")):
                t0 = time.monotonic()
                self.assertEqual(darwin.writable_files(me_pid), [])  # the open-file read alone is given up too
                self.assertLess(time.monotonic() - t0, 4)

    def test_group_and_session_are_read_apart_and_start_is_in_now_ticks_units(self):
        before = darwin.now_ticks()
        p = self.child("print('x', flush=True); import time; time.sleep(30)", preexec_fn=os.setpgrp)
        self.wait_line(p)
        after = darwin.now_ticks()
        child = next(q for q in darwin.snapshot().values() if q.pid == p.pid)
        self.assertEqual((child.pgid, child.sid), (p.pid, os.getsid(0)))  # its own group, still our session
        self.assertNotEqual(child.pgid, child.sid)
        self.assertLessEqual(before - 1_000_000, child.start)  # microseconds of wall time, as now_ticks
        self.assertLessEqual(child.start, after)

    def test_an_empty_argv0_with_an_agent_in_the_environment_is_no_agent(self):
        p = subprocess.Popen(["/bin/bash", "-c", 'exec -a "" /bin/sleep 30'], env={"EDITOR": "/opt/bin/claude"})
        self.addCleanup(self.stop, p)
        for _ in range(50):
            if darwin.argv_head(p.pid) == ["", "30"]:
                break
            time.sleep(0.05)
        self.assertEqual(darwin.argv_head(p.pid), ["", "30"])
        child = next(q for q in darwin.snapshot(("claude", "sleep")).values() if q.pid == p.pid)
        self.assertEqual(child.agent, "sleep")  # by its name; never "claude" from the environment

    def test_still_holds_last_pid_boot_id_mounts_and_disk(self):
        me = next(p for p in darwin.snapshot().values() if p.pid == os.getpid())
        self.assertTrue(darwin.still_holds(me.pid, me.start, me.sid))
        self.assertTrue(darwin.still_holds(me.pid, me.start, None))
        self.assertFalse(darwin.still_holds(me.pid, me.start + 1, None))
        self.assertFalse(darwin.still_holds(me.pid, me.start, me.sid + 1))
        a, b = darwin.last_pid(), darwin.last_pid()
        self.assertTrue(a and b and (b > a or b < 1000))  # in order, unless the counter wrapped
        self.assertRegex(darwin.boot_id() or "", r"^[0-9A-F-]{36}$")
        self.assertEqual(darwin.boot_id(), darwin.boot_id())
        self.assertIn(("/", False), darwin.mount_points())
        self.assertGreater(darwin.disk_written_bytes(), 0)
        self.assertEqual(darwin.counters_readable()[0], True)


if __name__ == "__main__":
    unittest.main()
