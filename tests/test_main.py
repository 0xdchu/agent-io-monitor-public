import sys
import time
import unittest
from pathlib import Path

from agent_io_monitor import __main__ as cli
from tests.helpers import EACH_GROUP_OTHER_BIT, temp_dir


class FakeMonitor:
    def __init__(self):
        self.calls = []

    def step(self, t, mono=None):
        self.calls.append((t, mono))


class Stop(Exception):
    pass


class RunLoopTest(unittest.TestCase):
    def test_loop_passes_wall_time_and_the_steady_clock_to_each_step(self):
        m, sleeps = FakeMonitor(), []

        def sleep(s):
            sleeps.append(s)
            if len(sleeps) == 3:
                raise Stop
        clock = iter([500.0, 560.0, 620.0])
        with self.assertRaises(Stop):
            cli.run_loop(m, 60, wall=lambda: 1_765_800_000.0, clock=lambda: next(clock), sleep=sleep,
                         tick=lambda: 0.0)
        self.assertEqual(m.calls, [(1_765_800_000.0, 500.0), (1_765_800_000.0, 560.0),
                                   (1_765_800_000.0, 620.0)])

    def test_steady_clock_is_the_boot_clock_which_counts_suspend(self):
        # CLOCK_MONOTONIC stops during suspend: a window over it would leave the sleep out and read a few
        # minutes of writes before and after a long suspend as a 15-minute rate
        real = time.clock_gettime
        asked = []

        def fake(clock_id):
            asked.append(clock_id)
            return 42.0
        cli.time.clock_gettime = fake
        try:
            self.assertEqual(cli.steady_clock(), 42.0)
        finally:
            cli.time.clock_gettime = real
        self.assertEqual(asked, [time.CLOCK_MONOTONIC if sys.platform == "darwin" else time.CLOCK_BOOTTIME])

    def test_steady_clock_on_macos_is_clock_monotonic_which_counts_sleep_there(self):
        # macOS has no CLOCK_BOOTTIME; its CLOCK_MONOTONIC keeps counting while the Mac sleeps (AIM-23)
        from unittest import mock
        asked = []
        with mock.patch.object(cli, "on_mac", return_value=True), \
                mock.patch.object(cli.time, "clock_gettime", side_effect=lambda c: asked.append(c) or 7.0):
            self.assertEqual(cli.steady_clock(), 7.0)
        self.assertEqual(asked, [time.CLOCK_MONOTONIC])


class RunWiringTest(unittest.TestCase):
    def setUp(self):
        import signal  # cmd_run takes both handlers and sets cli._stopping (AIM-12): give them back after each test
        self.addCleanup(setattr, cli, "_stopping", cli._stopping)  # runs last: a signal still pending finds it set
        for sig in (signal.SIGTERM, signal.SIGINT):
            self.addCleanup(signal.signal, sig, signal.getsignal(sig))
        cli._stopping = False

    def run_cmd(self, fake, **patches):
        """cmd_run with a fake monitor; returns what ended it (None, or the BaseException: a KeyboardInterrupt must not
        end the test run)."""
        import os
        from argparse import Namespace
        from unittest import mock
        with mock.patch.dict(os.environ, {"AIM_STATE": str(temp_dir(self))}), \
                mock.patch.object(cli, "Monitor", return_value=fake), mock.patch.object(cli, "log"), \
                mock.patch.multiple(cli, run_loop=patches.get("run_loop", cli.run_loop)):
            try:
                cli.cmd_run(Namespace(interval=60))
            except BaseException as e:
                return e
        return None

    def test_run_gives_the_monitor_the_kernel_pid_counter(self):
        import os
        import signal
        from argparse import Namespace
        from unittest import mock
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))

        from agent_io_monitor import procfs
        with mock.patch.dict(os.environ, {"AIM_STATE": str(temp_dir(self))}), \
                mock.patch.object(cli, "Monitor") as monitor, mock.patch.object(cli, "run_loop"), \
                mock.patch.object(cli, "log"), mock.patch.object(cli, "on_mac", return_value=False):
            cli.cmd_run(Namespace(interval=60))
        self.assertIs(monitor.call_args.kwargs["last_pid_fn"], procfs.last_pid)
        self.assertIs(monitor.call_args.kwargs["recheck_fn"], procfs.still_holds)
        self.assertIs(monitor.call_args.kwargs["ticks_fn"], procfs.boot_ticks)

    def test_run_on_macos_gives_the_monitor_the_darwin_backend(self):
        # AIM-23: every platform function comes from darwin, none from /proc
        import os
        import signal
        from argparse import Namespace
        from unittest import mock
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))

        from agent_io_monitor import darwin
        with mock.patch.dict(os.environ, {"AIM_STATE": str(temp_dir(self))}), \
                mock.patch.object(cli, "Monitor") as monitor, mock.patch.object(cli, "run_loop"), \
                mock.patch.object(cli, "log"), mock.patch.object(cli, "on_mac", return_value=True):
            cli.cmd_run(Namespace(interval=60))
        kw = monitor.call_args.kwargs
        self.assertEqual({k: kw[k] for k in ("disk_fn", "files_fn", "rank_fn", "boot_fn", "last_pid_fn", "recheck_fn",
                                             "ticks_fn")},
                         {"disk_fn": darwin.disk_written_bytes, "files_fn": darwin.writable_files,
                          "rank_fn": darwin.rank_files, "boot_fn": darwin.boot_id, "last_pid_fn": darwin.last_pid,
                          "recheck_fn": darwin.still_holds, "ticks_fn": darwin.now_ticks})
        with mock.patch.object(cli, "on_mac", return_value=True), \
                mock.patch.object(darwin, "snapshot", return_value={"mac": 1}) as mac_snap:
            self.assertEqual(kw["snapshot_fn"](), {"mac": 1})
        self.assertEqual(mac_snap.call_count, 1)

    def test_sigterm_ends_the_loop_and_saves_the_last_listing(self):
        # systemctl stop and restart send SIGTERM: the loop ends and the monitor saves before the process exits
        import os
        import signal
        from argparse import Namespace
        from unittest import mock
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))

        class Unhandled(BaseException):  # a guard: without the service's own handler, SIGTERM would end the test run
            pass

        def guard(*_):
            raise Unhandled
        signal.signal(signal.SIGTERM, guard)
        fake = mock.Mock()
        fake.step.side_effect = lambda *a: signal.raise_signal(signal.SIGTERM)
        with mock.patch.dict(os.environ, {"AIM_STATE": str(temp_dir(self))}), \
                mock.patch.object(cli, "Monitor", return_value=fake), mock.patch.object(cli, "log"), \
                self.assertRaises(SystemExit) as end:
            cli.cmd_run(Namespace(interval=60))
        fake.save_on_stop.assert_called_once_with()
        self.assertEqual(end.exception.code, 0)  # systemd counts a clean stop only on exit 0

    def test_a_second_sigterm_during_the_stop_save_is_ignored(self):
        # AIM-11: systemctl may send SIGTERM again while the monitor saves; the save must finish
        import os
        import signal
        from argparse import Namespace
        from unittest import mock
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))

        class Unhandled(BaseException):
            pass

        def guard(*_):
            raise Unhandled
        signal.signal(signal.SIGTERM, guard)
        finished = []

        def save():
            signal.raise_signal(signal.SIGTERM)
            finished.append(True)
        fake = mock.Mock()
        fake.step.side_effect = lambda *a: signal.raise_signal(signal.SIGTERM)
        fake.save_on_stop.side_effect = save
        with mock.patch.dict(os.environ, {"AIM_STATE": str(temp_dir(self))}), \
                mock.patch.object(cli, "Monitor", return_value=fake), mock.patch.object(cli, "log"), \
                self.assertRaises(SystemExit) as end:
            cli.cmd_run(Namespace(interval=60))
        self.assertEqual((finished, end.exception.code), ([True], 0))

    def test_sigint_and_sigterm_pending_together_still_save_once(self):
        # (raise_signal, not os.kill: it goes to this thread, so no other thread of the test run can take the signal)
        # AIM-12 review MAJOR 1: both signals are blocked, sent, then unblocked inside the loop; CPython runs the SIGINT
        # handler first and SIGTERM is still pending when the finally starts: the save must still happen, once
        import signal
        from unittest import mock

        def loop(m, interval):
            both = {signal.SIGINT, signal.SIGTERM}
            old = signal.pthread_sigmask(signal.SIG_BLOCK, both)
            signal.raise_signal(signal.SIGINT)
            signal.raise_signal(signal.SIGTERM)
            signal.pthread_sigmask(signal.SIG_SETMASK, old)
        fake = mock.Mock()
        ended = self.run_cmd(fake, run_loop=loop)
        fake.save_on_stop.assert_called_once_with()
        self.assertIsInstance(ended, (KeyboardInterrupt, SystemExit))  # which one depends on the order: either is fine

    def test_sigint_then_sigterm_during_the_save_after_sigterm_ended_the_loop(self):
        # AIM-12: SIGTERM ends the loop (exit 0); SIGINT and SIGTERM during the save must not cut it short
        import signal
        from unittest import mock
        finished = []

        def save():
            signal.raise_signal(signal.SIGINT)
            signal.raise_signal(signal.SIGTERM)
            finished.append(True)
        fake = mock.Mock()
        fake.step.side_effect = lambda *a: signal.raise_signal(signal.SIGTERM)
        fake.save_on_stop.side_effect = save
        ended = self.run_cmd(fake)
        self.assertEqual(finished, [True])
        fake.save_on_stop.assert_called_once_with()
        self.assertIsInstance(ended, SystemExit)
        self.assertEqual(ended.code, 0)

    def test_sigterm_during_the_save_after_sigint_ended_the_loop(self):
        # AIM-12: SIGINT ends the loop (KeyboardInterrupt); a SIGTERM during the save must not cut it short
        import signal
        from unittest import mock
        finished = []

        def save():
            signal.raise_signal(signal.SIGTERM)
            finished.append(True)
        fake = mock.Mock()
        fake.step.side_effect = lambda *a: signal.raise_signal(signal.SIGINT)
        fake.save_on_stop.side_effect = save
        ended = self.run_cmd(fake)
        self.assertEqual(finished, [True])
        fake.save_on_stop.assert_called_once_with()
        self.assertIsInstance(ended, KeyboardInterrupt)

    def test_sigterm_during_the_save_after_an_error_in_the_loop(self):
        # AIM-12: an exit that is not a signal (run_loop raises) sets the flag in the finally: the save is not cut short
        import signal
        from unittest import mock
        finished = []

        def save():
            signal.raise_signal(signal.SIGTERM)
            finished.append(True)
        fake = mock.Mock()
        fake.save_on_stop.side_effect = save
        ended = self.run_cmd(fake, run_loop=mock.Mock(side_effect=RuntimeError("boom")))
        self.assertEqual(finished, [True])
        fake.save_on_stop.assert_called_once_with()
        self.assertIsInstance(ended, RuntimeError)

    def test_sigterm_inside_a_real_step_saves_the_last_whole_listing(self):
        # AIM-11: a real Monitor and Tracker; SIGTERM arrives while the second sample is being assigned, so the
        # listing saved is the first one, never a half-taken second
        import json
        import os
        import signal
        from argparse import Namespace
        from unittest import mock

        from agent_io_monitor.service import Monitor
        from agent_io_monitor.store import Store
        from tests.helpers import proc, snap
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))

        class Unhandled(BaseException):
            pass

        def guard(*_):
            raise Unhandled
        signal.signal(signal.SIGTERM, guard)
        d = temp_dir(self)
        snaps = iter([snap(proc(1, 0, start=0), proc(2, 1, comm="codex", agent=True, start=1000)),
                      snap(proc(1, 0, start=0), proc(2, 1, comm="codex", agent=True, start=1000),
                           proc(5, 2, start=1010))])
        m = Monitor(Store(d), snapshot_fn=lambda: next(snaps), disk_fn=lambda: 0, send_fn=lambda text: (True, None),
                    files_fn=lambda pid: [], boot_fn=lambda: "boot-a")
        spread, calls = m.tracker._spread, []

        def cut(*a):
            calls.append(1)
            if len(calls) == 2:
                signal.raise_signal(signal.SIGTERM)
            return spread(*a)
        m.tracker._spread = cut
        with mock.patch.dict(os.environ, {"AIM_STATE": str(d)}), mock.patch.object(cli, "Monitor", return_value=m), \
                mock.patch.object(cli, "log"), mock.patch("agent_io_monitor.service.log"), \
                self.assertRaises(SystemExit) as end:
            cli.cmd_run(Namespace(interval=0))
        saved = json.loads((d / "sessions.json").read_text())
        self.assertEqual(([pid for pid, _, _ in saved["listed"]], end.exception.code), ([1, 2], 0))

    def test_the_stop_handler_ends_the_loop_once_and_then_returns(self):
        # AIM-11, AIM-12: the first call raises (SIGTERM: SystemExit 0, SIGINT: KeyboardInterrupt); a later call of
        # either signal returns None, and a real SIGTERM then does not interrupt anything
        import os
        import signal
        signal.signal(signal.SIGTERM, cli._stop)
        for sig, error in ((signal.SIGTERM, SystemExit), (signal.SIGINT, KeyboardInterrupt)):
            with self.subTest(first=sig):
                cli._stopping = False
                with self.assertRaises(error) as end:
                    cli._stop(sig, None)
                if error is SystemExit:
                    self.assertEqual(end.exception.code, 0)
                self.assertIsNone(cli._stop(signal.SIGTERM, None))
                self.assertIsNone(cli._stop(signal.SIGINT, None))
                signal.raise_signal(signal.SIGTERM)  # the installed handler returns: no exception here

    def test_any_other_exit_from_the_loop_still_saves(self):
        import os
        import signal
        from argparse import Namespace
        from unittest import mock
        fake, during = mock.Mock(), []
        fake.save_on_stop.side_effect = lambda: during.append(cli._stopping)
        with mock.patch.dict(os.environ, {"AIM_STATE": str(temp_dir(self))}), \
                mock.patch.object(cli, "Monitor", return_value=fake), mock.patch.object(cli, "log"), \
                mock.patch.object(cli, "run_loop", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            cli.cmd_run(Namespace(interval=60))
        self.assertEqual(during, [True])  # the flag is set before the save: a signal then does not cut it short


def make_0644(path: bytes) -> bool:
    """A new file at a byte path, mode 0644; False where the file system refuses a name that is not UTF-8 (APFS on
    macOS: EILSEQ), since no such name can exist there; the other names are still made and checked."""
    import errno
    import os
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT, 0o644)
    except OSError as e:
        if e.errno == errno.EILSEQ:
            return False
        raise
    os.close(fd)
    os.chmod(path, 0o644)
    return True


class DoctorTest(unittest.TestCase):
    """Intent O4: one row per check (OK, WARN or FAIL), exit 1 only when a check failed."""
    CHECKS = ["write counters", "ASLR", "state folder", "sender", "config files", "service", "agents", "drive"]

    def setUp(self):
        import subprocess
        from unittest import mock
        from tests.helpers import proc, snap
        linux = mock.patch.object(cli.sys, "platform", "linux")  # these rows are the Linux ones; macOS: MacDoctorTest
        linux.start()
        self.addCleanup(linux.stop)
        drive = mock.patch.object(cli.smart, "doctor_row", return_value=("OK", "drive", "disk0: 3.8 TB written"))
        self.drive_row = drive.start()  # AIM-28: the real drive is never read in these tests
        self.addCleanup(drive.stop)
        self.subprocess = subprocess
        self.tmp = temp_dir(self)
        self.proc_root = self.tmp / "proc"
        (self.proc_root / "thread-self").mkdir(parents=True)
        (self.proc_root / "thread-self" / "io").write_text("rchar: 1\nwchar: 2\nwrite_bytes: 4096\n")
        (self.proc_root / "sys" / "kernel").mkdir(parents=True)
        (self.proc_root / "sys" / "kernel" / "randomize_va_space").write_text("2\n")
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.state = self.tmp / "state"
        self.sender = self.tmp / "my-sender"
        self.marker = self.tmp / "sender-ran"
        self.sender.write_text(f"#!/bin/sh\ntouch '{self.marker}'\n")
        self.sender.chmod(0o755)
        self.env = {"AIM_STATE": str(self.state), "AIM_SEND": str(self.sender)}
        self.calls = []
        self.service = ("active\n", 0)
        self.snapshot = lambda: snap(proc(10, 1, comm="claude", agent=True, cwd="/secret/work"),
                                     proc(11, 1, comm="claude", agent=True),
                                     proc(12, 1, comm="codex", agent=True), proc(13, 10, comm="bash"))

    def run_(self, cmd, **kw):
        self.calls.append((cmd, kw))
        if isinstance(self.service, BaseException):
            raise self.service
        out, rc = self.service
        return self.subprocess.CompletedProcess(cmd, rc, out, "")

    def rows(self, which=lambda n: None):
        rows = cli.doctor(proc_root=self.proc_root, env=self.env, home=self.home, which=which, run=self.run_,
                          snapshot_fn=self.snapshot)
        self.assertEqual([r[1] for r in rows], self.CHECKS)
        for level, _, detail in rows:
            self.assertIn(level, ("OK", "WARN", "FAIL"))
            self.assertIsInstance(detail, str)
        return {check: (level, detail) for level, check, detail in rows}

    def test_all_good(self):
        r = self.rows()
        self.assertEqual({k: v[0] for k, v in r.items()}, dict.fromkeys(self.CHECKS, "OK"))
        self.assertIn(str(self.sender), r["sender"][1])
        self.assertRegex(r["agents"][1], r"claude\D{0,4}2\b")
        self.assertRegex(r["agents"][1], r"codex\D{0,4}1\b")
        self.assertNotIn("bash", r["agents"][1])
        self.assertNotIn("/secret/work", r["agents"][1])

    def test_service_is_asked_of_systemd_with_a_timeout(self):
        self.rows()
        cmd, kw = self.calls[0]
        self.assertEqual(cmd, ["systemctl", "--user", "is-active", "agent-io-monitor"])
        self.assertLessEqual(kw.get("timeout") or 999, 5)

    def test_unreadable_counters_fail(self):
        (self.proc_root / "thread-self" / "io").unlink()
        self.assertEqual(self.rows()["write counters"][0], "FAIL")

    def test_counters_without_write_bytes_fail(self):
        (self.proc_root / "thread-self" / "io").write_text("rchar: 1\n")
        self.assertEqual(self.rows()["write counters"][0], "FAIL")

    def test_aslr_off_or_unreadable_warns(self):
        f = self.proc_root / "sys" / "kernel" / "randomize_va_space"
        for value in ("1\n", "0\n", None):
            with self.subTest(value=value):
                if value is None:
                    f.unlink()
                else:
                    f.write_text(value)
                self.assertEqual(self.rows()["ASLR"][0], "OK" if value == "1\n" else "WARN")

    def test_state_folder_is_created_and_left_without_the_probe(self):
        self.assertEqual(self.rows()["state folder"][0], "OK")
        self.assertEqual(list(self.state.iterdir()), [])

    def test_state_folder_that_cannot_be_written_fails(self):
        self.state.write_text("a file, not a folder")
        self.assertEqual(self.rows()["state folder"][0], "FAIL")

    def test_sender_none_missing_or_not_executable_fails(self):
        del self.env["AIM_SEND"]
        r = self.rows()
        self.assertEqual(r["sender"][0], "FAIL")
        self.assertIn("AIM_SEND", r["sender"][1])
        self.env["AIM_SEND"] = str(self.tmp / "nope")
        self.assertEqual(self.rows()["sender"][0], "FAIL")
        self.sender.chmod(0o644)
        self.env["AIM_SEND"] = str(self.sender)
        self.assertEqual(self.rows()["sender"][0], "FAIL")

    def test_sender_given_as_a_bare_name_is_looked_up_on_the_path_like_a_send(self):
        self.env["AIM_SEND"] = "mysend"
        r = self.rows(which=lambda n: str(self.sender) if n == "mysend" else None)
        self.assertEqual(r["sender"][0], "OK")
        self.assertIn(str(self.sender), r["sender"][1])
        self.assertEqual(self.rows()["sender"][0], "FAIL")

    def test_sender_that_is_a_folder_fails(self):
        self.env["AIM_SEND"] = str(self.tmp)
        self.assertEqual(self.rows()["sender"][0], "FAIL")

    def test_service_check_names_systemds_own_reason(self):
        import subprocess

        def run(cmd, **kw):
            self.calls.append((cmd, kw))
            return subprocess.CompletedProcess(cmd, 1, "", "Failed to connect to bus: No medium found\n")
        rows = cli.doctor(proc_root=self.proc_root, env=self.env, home=self.home, which=lambda n: None, run=run,
                          snapshot_fn=self.snapshot)
        level, _, detail = [r for r in rows if r[1] == "service"][0]
        self.assertEqual(level, "WARN")
        self.assertIn("Failed to connect to bus", detail)

    def test_agent_names_come_from_the_given_environment(self):
        self.assertEqual(cli.agents({"AIM_AGENTS": "a, b,,"}), ("a", "b"))
        self.assertEqual(cli.agents({}), cli.procfs.DEFAULT_AGENTS)

    def test_sender_found_by_the_default_order(self):
        del self.env["AIM_SEND"]
        r = self.rows(which=lambda n: "/usr/bin/notify-send" if n == "notify-send" else None)
        self.assertEqual(r["sender"][0], "OK")
        self.assertIn("aim-desktop-send", r["sender"][1])

    def test_service_not_active_or_systemd_unreachable_warns(self):
        for service in (("inactive\n", 3), FileNotFoundError("systemctl"),
                        self.subprocess.TimeoutExpired("systemctl", 5)):
            with self.subTest(service=service):
                self.service = service
                self.assertEqual(self.rows()["service"][0], "WARN")

    def test_agents_none_running_or_unreadable(self):
        self.snapshot = lambda: {}
        self.assertEqual(self.rows()["agents"][0], "OK")

        def broken():
            raise OSError("too many open files")
        self.snapshot = broken
        self.assertEqual(self.rows()["agents"][0], "WARN")

    def test_doctor_writes_nothing_outside_the_state_folder(self):
        self.rows()
        self.assertEqual(list(self.home.iterdir()), [])
        self.assertEqual(sorted(x.name for x in self.tmp.iterdir()), ["home", "my-sender", "proc", "state"])

    def test_config_files_readable_by_others_warn_by_name(self):
        """AIM-20 O6: missing folder OK, empty OK, a 0644 *.env WARN naming it, 0600 OK."""
        self.assertEqual(self.rows()["config files"][0], "OK")
        cfg = self.home / ".config" / "agent-io-monitor"
        cfg.mkdir(parents=True)
        self.assertEqual(self.rows()["config files"][0], "OK")
        tg, hook, other = cfg / "telegram.env", cfg / "webhook.env", cfg / "notes.txt"
        for f in (tg, hook, other):
            f.write_text("X=1\n")
        tg.chmod(0o644)
        hook.chmod(0o600)
        other.chmod(0o644)
        level, detail = self.rows()["config files"]
        self.assertEqual(level, "WARN")
        self.assertIn(str(tg), detail)
        self.assertNotIn(str(hook), detail)
        self.assertNotIn(str(other), detail)
        self.assertIn("chmod 600", detail)
        for mode in EACH_GROUP_OTHER_BIT:  # any bit for group or others, not only read (guardrail 1)
            with self.subTest(mode=oct(mode)):
                tg.chmod(mode)
                level, detail = self.rows()["config files"]
                self.assertEqual(level, "WARN")
                self.assertIn(str(tg), detail)
        hook.chmod(0o604)  # two open files: both named
        level, detail = self.rows()["config files"]
        self.assertEqual(level, "WARN")
        self.assertIn(str(tg), detail)
        self.assertIn(str(hook), detail)
        tg.chmod(0o600)
        hook.chmod(0o600)
        self.assertEqual(self.rows()["config files"][0], "OK")

    def test_config_files_unlistable_folder_dangling_link_and_folder_named_env(self):
        """AIM-20 O6: a folder that cannot be listed warns; only regular files (or links to them) count."""
        import os
        cfg = self.home / ".config" / "agent-io-monitor"
        cfg.mkdir(parents=True)
        tg = cfg / "telegram.env"
        tg.write_text("X=1\n")
        tg.chmod(0o644)
        os.symlink(self.home / "nowhere", cfg / "gone.env")
        (cfg / "dir.env").mkdir(mode=0o755)
        level, detail = self.rows()["config files"]
        self.assertEqual(level, "WARN")
        self.assertIn(str(tg), detail)
        self.assertNotIn("gone.env", detail)
        self.assertNotIn("dir.env", detail)
        tg.chmod(0o600)
        self.assertEqual(self.rows()["config files"][0], "OK")
        # a link to a real file (dotfiles managers): judged by the file it points to, as the senders read it
        real = self.home / "dotfiles"
        real.mkdir()
        (real / "w.env").write_text("X=1\n")
        (real / "w.env").chmod(0o600)
        os.symlink(real / "w.env", cfg / "webhook.env")
        self.assertEqual(self.rows()["config files"][0], "OK")
        (real / "w.env").chmod(0o644)
        level, detail = self.rows()["config files"]
        self.assertEqual(level, "WARN")
        self.assertIn(str(cfg / "webhook.env"), detail)
        (real / "w.env").chmod(0o600)
        if os.geteuid() != 0:  # root lists any folder
            cfg.chmod(0o311)  # can enter, cannot list
            self.addCleanup(cfg.chmod, 0o755)
            level, detail = self.rows()["config files"]
            self.assertEqual(level, "WARN")
            self.assertIn(str(cfg), detail)

    def test_config_file_names_with_control_characters_stay_on_one_row(self):
        cfg = self.home / ".config" / "agent-io-monitor"
        cfg.mkdir(parents=True)
        odd = cfg / "a\nb.env"
        odd.write_text("X=1\n")
        odd.chmod(0o644)
        level, detail = self.rows()["config files"]
        self.assertEqual(level, "WARN")
        self.assertNotIn("\n", detail)
        self.assertIn("a\\nb.env", detail)

    def test_names_a_terminal_would_not_print_are_escaped_and_rows_stay_one_line(self):
        """Run 2: C1 controls, line separators, bytes that are not UTF-8, and the folder path itself."""
        import os
        home = temp_dir(self) / "h\nome\u2028x"
        cfg = home / ".config" / "agent-io-monitor"
        cfg.mkdir(parents=True)
        odd = ("a\x85b.env", "c\u2028d.env", "e\u202ef.env", "g\u200bh.env", "i\u2029j.env", "k\x7fl.env",
               "m\tn.env", "o\x1bp.env")
        not_utf8 = make_0644(os.fsencode(cfg) + b"/\xff.env")
        for o in odd:
            self.assertTrue(make_0644(os.fsencode(cfg) + b"/" + o.encode()))
        # odd characters in the paths of the other rows too: the state folder and the sender
        state = os.fsdecode(os.fsencode(temp_dir(self)) + b"/st\nate\xff" + "\u2028".encode())
        env = dict(self.env, AIM_STATE=state, AIM_SEND="/nowhere/se\nnder\x85\u202e")
        rows = cli.doctor(proc_root=self.proc_root, env=env, home=home, which=lambda n: None, run=self.run_,
                          snapshot_fn=self.snapshot)
        named = {n: d for _, n, d in rows}
        self.assertIn("st\\nate", named["state folder"])
        self.assertIn("se\\nnder", named["sender"])
        for level, name, detail in rows:
            with self.subTest(check=name):
                detail.encode("utf-8")  # strict: a lone surrogate would raise here, as print does
                self.assertFalse(any(not c.isprintable() for c in detail), repr(detail))
        detail = [d for _, n, d in rows if n == "config files"][0]
        if not_utf8:
            self.assertIn("\\udcff.env", detail)
        self.assertIn("a\\x85b.env", detail)
        self.assertIn("c\\u2028d.env", detail)
        for o in odd:
            self.assertIn(o.encode("unicode_escape").decode(), detail)

    def test_doctor_prints_odd_names_under_a_strict_stdout_without_a_traceback(self):
        import os
        import subprocess
        import sys
        home = temp_dir(self)
        cfg = home / ".config" / "agent-io-monitor"
        cfg.mkdir(parents=True)
        shown = "\\udcff.env"
        if not make_0644(os.fsencode(cfg) + b"/\xff.env"):  # APFS: an odd name it does accept, a C1 control
            self.assertTrue(make_0644(os.fsencode(cfg) + "/a\x85\u2028b.env".encode()))
            shown = "a\\x85\\u2028b.env"
        env = {"HOME": str(home), "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C.UTF-8",
               "PYTHONIOENCODING": "utf-8:strict", "AIM_SEND": "/bin/true",
               "AIM_STATE": str(temp_dir(self)), "PYTHONPATH": str(Path(__file__).resolve().parent.parent),
               "AIM_SMART_DEVICE": "-"}  # AIM-28: refused before anything runs, so no test reads the real drive
        p = subprocess.run([sys.executable, "-m", "agent_io_monitor", "doctor"], capture_output=True, text=True,
                           env=env, timeout=60)
        self.assertNotIn("Traceback", p.stderr)
        self.assertIn("config files", p.stdout)
        self.assertIn(shown, p.stdout)
        self.assertIn("agents", p.stdout)  # the rows after it still print

    def test_the_doctor_help_names_every_check(self):
        import subprocess
        import sys
        out = subprocess.run([sys.executable, "-m", "agent_io_monitor", "--help"], capture_output=True, text=True,
                             timeout=30).stdout
        self.assertIn("config files", " ".join(out.split()))
        self.assertIn("drive (SMART)", " ".join(out.split()))

    def test_doctor_lists_processes_with_the_agent_names_of_the_given_environment(self):
        """AIM-20 O8: through doctor itself, with no snapshot_fn, on a fake /proc."""
        from tests.test_procfs import make_proc
        make_proc(self.proc_root, 4242, 1, "foo", ["foo"], 0, {4242: 0})
        make_proc(self.proc_root, 4243, 1, "claude", ["claude"], 0, {4243: 0})
        env = dict(self.env, AIM_AGENTS="foo")
        rows = cli.doctor(proc_root=self.proc_root, env=env, home=self.home, which=lambda n: None, run=self.run_)
        detail = [r for r in rows if r[1] == "agents"][0][2]
        self.assertRegex(detail, r"foo\D{0,4}1\b")
        self.assertNotIn("claude", detail)

    def test_doctor_sends_nothing(self):
        self.rows()
        self.assertEqual([c[0][0] for c in self.calls], ["systemctl"])
        self.assertFalse(self.marker.exists())  # the sender itself never ran, by any path

    def test_not_linux_no_proc_at_all(self):
        import shutil
        shutil.rmtree(self.proc_root)
        r = self.rows()
        self.assertEqual(r["write counters"][0], "FAIL")
        self.assertEqual(r["ASLR"][0], "WARN")

    def test_every_warn_or_fail_row_says_why(self):
        import shutil
        shutil.rmtree(self.proc_root)
        del self.env["AIM_SEND"]
        self.service = FileNotFoundError("systemctl")
        self.state.write_text("x")

        def broken():
            raise OSError("x")
        self.snapshot = broken
        r = self.rows()
        self.assertEqual({k: v[0] for k, v in r.items()},
                         {"write counters": "FAIL", "ASLR": "WARN", "state folder": "FAIL", "sender": "FAIL",
                          "config files": "OK", "service": "WARN", "agents": "WARN", "drive": "OK"})
        for check, (level, detail) in r.items():
            self.assertTrue(detail.strip(), check)


class DriveTest(unittest.TestCase):
    """AIM-28 O4 to O6: the drive line in test-alert and report, the drive row in doctor, the reader in the service."""
    LINE = "Drive (SMART): 3.8 TB written so far, 0% of its rated life used, spare 100%."

    def test_doctor_ends_with_the_drive_row_and_a_warn_keeps_exit_0(self):
        import contextlib
        import io
        from unittest import mock
        warn = ("WARN", "drive", "smartctl not found: install smartmontools")
        with mock.patch.object(cli.smart, "doctor_row", return_value=warn) as row, \
                mock.patch.object(cli, "_common_rows", return_value=[("OK", "sender", "x")]), \
                mock.patch.object(cli, "_systemd_row", return_value=("OK", "service", "active")), \
                mock.patch.object(cli, "_linux_counter_rows", return_value=[("OK", "write counters", "ok")]):
            rows = cli.doctor(env={"AIM_X": "1"}, home="/h", platform="linux", snapshot_fn=lambda: {})
            out = io.StringIO()
            with mock.patch.object(cli, "doctor", return_value=rows), contextlib.redirect_stdout(out):
                rc = cli.main(["doctor"])
        self.assertEqual(rows[-1], warn)
        self.assertEqual(row.call_args.kwargs["env"], {"AIM_X": "1"})
        self.assertEqual(row.call_args.kwargs["home"], "/h")
        self.assertEqual(row.call_args.kwargs["platform"], "linux")
        self.assertEqual(rc, 0)
        self.assertIn("WARN drive: smartctl not found", out.getvalue())

    def test_test_alert_carries_the_drive_line(self):
        import contextlib
        import io
        import os
        from unittest import mock
        for line in (self.LINE, None):
            with self.subTest(line=line), mock.patch.dict(os.environ, {"AIM_STATE": str(temp_dir(self))}), \
                    mock.patch.object(cli.smart, "alert_line", return_value=line), \
                    mock.patch.object(cli.notify, "send", return_value=(True, None)) as send, \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(["test-alert"]), 0)
                text = send.call_args.args[0]
                self.assertTrue(text.startswith("✅ agent-io-monitor is running"))
                if line:
                    self.assertEqual(text.splitlines()[-1], line)
                else:
                    self.assertNotIn("Drive", text)

    def test_report_ends_with_the_drive_now(self):
        import contextlib
        import io
        from unittest import mock
        rep = {"day": "2026-12-23", "samples": 2, "first": 0, "last": 3600, "agents": {"omlx-server": 5_000_000},
               "disk": 10_000_000}
        out = io.StringIO()
        with mock.patch.object(cli, "Store") as store, mock.patch.object(cli, "state_dir", return_value="/s"), \
                mock.patch.object(cli.smart, "report_line", return_value="drive now: 3.8 TB written so far"), \
                contextlib.redirect_stdout(out):
            store.return_value.report.return_value = rep
            self.assertEqual(cli.main(["report", "2026-12-23"]), 0)
        lines = out.getvalue().splitlines()
        self.assertIn("omlx-server", lines[1])
        self.assertEqual(lines[-1], "  drive now: 3.8 TB written so far")

    def test_report_without_data_is_unchanged(self):
        import contextlib
        import io
        from unittest import mock
        out = io.StringIO()
        with mock.patch.object(cli, "Store") as store, mock.patch.object(cli, "state_dir", return_value="/s"), \
                mock.patch.object(cli.smart, "report_line") as line, contextlib.redirect_stdout(out):
            store.return_value.report.return_value = None
            self.assertEqual(cli.main(["report", "2026-12-23"]), 1)
        self.assertEqual(out.getvalue(), "no data for 2026-12-23\n")
        line.assert_not_called()

    def test_the_service_gets_the_reader_on_both_systems(self):
        import os
        import signal
        from argparse import Namespace
        from unittest import mock
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))
        self.addCleanup(signal.signal, signal.SIGINT, signal.getsignal(signal.SIGINT))
        self.addCleanup(setattr, cli, "_stopping", cli._stopping)
        for mac in (False, True):
            with self.subTest(mac=mac), mock.patch.dict(os.environ, {"AIM_STATE": str(temp_dir(self))}), \
                    mock.patch.object(cli, "Monitor") as monitor, mock.patch.object(cli, "run_loop"), \
                    mock.patch.object(cli, "log"), mock.patch.object(cli, "on_mac", return_value=mac):
                cli.cmd_run(Namespace(interval=60))
                self.assertIs(monitor.call_args.kwargs["drive_fn"], cli.smart.alert_line)


class DoctorCommandTest(unittest.TestCase):
    def _main(self, rows):
        import contextlib
        import io
        from unittest import mock
        out = io.StringIO()
        with mock.patch.object(cli, "doctor", return_value=rows), contextlib.redirect_stdout(out):
            rc = cli.main(["doctor"])
        return rc, out.getvalue()

    def test_prints_one_line_per_row_and_exits_0_without_a_failure(self):
        rc, out = self._main([("OK", "write counters", "readable"), ("WARN", "service", "inactive")])
        self.assertEqual(rc, 0)
        self.assertEqual(out.splitlines(), ["OK   write counters: readable", "WARN service: inactive"])

    def test_exits_1_when_a_check_failed(self):
        rc, out = self._main([("OK", "write counters", "readable"), ("FAIL", "sender", "none")])
        self.assertEqual(rc, 1)
        self.assertIn("FAIL sender: none", out)



class DoctorAim21Test(unittest.TestCase):
    """AIM-21 O6 (a backslash shown as \\) and O7 (no home folder)."""
    setUp = DoctorTest.setUp
    run_ = DoctorTest.run_

    def doctor(self, env, home=None, which=lambda n: None):
        rows = cli.doctor(proc_root=self.proc_root, env=env, home=home, which=which, run=self.run_,
                          snapshot_fn=self.snapshot)
        self.assertEqual([r[1] for r in rows], DoctorTest.CHECKS)
        return {check: (level, detail) for level, check, detail in rows}

    def test_a_backslash_is_shown_doubled_so_it_never_reads_as_an_escape(self):
        import os
        home = temp_dir(self)
        cfg = home / ".config" / "agent-io-monitor"
        cfg.mkdir(parents=True)
        for name in ("a\\nb.env", "c\nd.env"):
            fd = os.open(cfg / name, os.O_WRONLY | os.O_CREAT, 0o644)
            os.close(fd)
            os.chmod(cfg / name, 0o644)
        r = self.doctor(self.env, home=home)
        detail = r["config files"][1]
        self.assertIn("a\\\\nb.env", detail)
        self.assertIn("c\\nd.env", detail)
        self.assertNotIn("a\\nb.env", detail.replace("a\\\\nb.env", ""))

    def _no_home(self):
        from unittest import mock
        return mock.patch.object(Path, "home", side_effect=RuntimeError("Could not determine home directory."))

    def test_without_a_home_folder_doctor_reports_instead_of_crashing(self):
        env = {}  # no AIM_STATE, no AIM_SEND
        with self._no_home():
            r = self.doctor(env)
        self.assertEqual(r["state folder"][0], "FAIL")
        self.assertIn("home folder unknown: set HOME or AIM_STATE", r["state folder"][1])
        self.assertEqual(r["config files"][0], "WARN")
        self.assertIn("home folder unknown", r["config files"][1])
        self.assertEqual(r["sender"][0], "FAIL")
        self.assertEqual(r["write counters"][0], "OK")
        self.assertEqual(r["agents"][0], "OK")

    def test_without_a_home_folder_aim_state_and_the_sender_order_still_hold(self):
        with self._no_home():
            r = self.doctor({"AIM_STATE": str(self.state)}, which=lambda n: "/usr/bin/notify-send")
        self.assertEqual(r["state folder"][0], "OK")
        self.assertEqual(r["sender"][0], "OK")
        self.assertIn("aim-desktop-send", r["sender"][1])
        with self._no_home():
            r = self.doctor({"AIM_STATE": str(self.state), "AIM_SEND": str(self.sender)})
        self.assertEqual(r["sender"], ("OK", f"{self.sender} (AIM_SEND)"))

    def test_the_state_folder_is_unchanged_with_a_home(self):
        import os
        from unittest import mock
        from agent_io_monitor import store
        with mock.patch.dict(os.environ, {"HOME": str(self.home)}):
            os.environ.pop("AIM_STATE", None)
            self.assertEqual(store.state_dir(), self.home / ".local" / "state" / "agent-io-monitor")
            self.assertEqual(store.default_dir(self.home), store.state_dir())
            r = self.doctor({"AIM_SEND": str(self.sender)}, home=self.home)
        self.assertEqual(r["state folder"][0], "OK")
        self.assertIn(str(self.home / ".local" / "state" / "agent-io-monitor"), r["state folder"][1])

    def test_doctor_as_a_program_without_home_or_password_entry(self):
        import os
        import subprocess
        import sys
        site = temp_dir(self)
        (site / "sitecustomize.py").write_text(
            "import pwd\n\ndef _none(uid):\n    raise KeyError(uid)\n\npwd.getpwuid = _none\n")
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C.UTF-8",
               "PYTHONPATH": f"{site}:{Path(__file__).resolve().parent.parent}",
               "AIM_SMART_DEVICE": "-"}  # AIM-28: refused before anything runs, so no test reads the real drive
        probe = subprocess.run([sys.executable, "-c", "import pathlib; pathlib.Path.home()"], capture_output=True,
                               text=True, env=env, timeout=30)
        self.assertRegex(probe.stderr.strip().splitlines()[-1], r"^(RuntimeError|KeyError)\b")  # no home folder
        # can be found: Python 3.12 raises RuntimeError, 3.9 (the macOS system python) the pwd KeyError
        p = subprocess.run([sys.executable, "-m", "agent_io_monitor", "doctor"], capture_output=True, text=True,
                           env=env, timeout=60)
        self.assertNotIn("Traceback", p.stderr)
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertRegex(p.stdout, r"(?m)^FAIL state folder: .*home folder unknown: set HOME or AIM_STATE")
        self.assertRegex(p.stdout, r"(?m)^WARN config files: .*home folder unknown")
        self.assertIn("agents:", p.stdout)


if __name__ == "__main__":
    unittest.main()
