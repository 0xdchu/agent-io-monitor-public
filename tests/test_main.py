import time
import unittest

from agent_io_monitor import __main__ as cli
from tests.helpers import temp_dir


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
        self.assertEqual(asked, [time.CLOCK_BOOTTIME])


class RunWiringTest(unittest.TestCase):
    def test_run_gives_the_monitor_the_kernel_pid_counter(self):
        import os
        import signal
        from argparse import Namespace
        from unittest import mock
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))

        from agent_io_monitor import procfs
        with mock.patch.dict(os.environ, {"AIM_STATE": str(temp_dir(self))}), \
                mock.patch.object(cli, "Monitor") as monitor, mock.patch.object(cli, "run_loop"), \
                mock.patch.object(cli, "log"):
            cli.cmd_run(Namespace(interval=60))
        self.assertIs(monitor.call_args.kwargs["last_pid_fn"], procfs.last_pid)
        self.assertIs(monitor.call_args.kwargs["recheck_fn"], procfs.still_holds)
        self.assertIs(monitor.call_args.kwargs["ticks_fn"], procfs.boot_ticks)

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
        fake.step.side_effect = lambda *a: os.kill(os.getpid(), signal.SIGTERM)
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
            os.kill(os.getpid(), signal.SIGTERM)
            finished.append(True)
        fake = mock.Mock()
        fake.step.side_effect = lambda *a: os.kill(os.getpid(), signal.SIGTERM)
        fake.save_on_stop.side_effect = save
        with mock.patch.dict(os.environ, {"AIM_STATE": str(temp_dir(self))}), \
                mock.patch.object(cli, "Monitor", return_value=fake), mock.patch.object(cli, "log"), \
                self.assertRaises(SystemExit) as end:
            cli.cmd_run(Namespace(interval=60))
        self.assertEqual((finished, end.exception.code), ([True], 0))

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
                os.kill(os.getpid(), signal.SIGTERM)
            return spread(*a)
        m.tracker._spread = cut
        with mock.patch.dict(os.environ, {"AIM_STATE": str(d)}), mock.patch.object(cli, "Monitor", return_value=m), \
                mock.patch.object(cli, "log"), mock.patch("agent_io_monitor.service.log"), \
                self.assertRaises(SystemExit) as end:
            cli.cmd_run(Namespace(interval=0))
        saved = json.loads((d / "sessions.json").read_text())
        self.assertEqual(([pid for pid, _, _ in saved["listed"]], end.exception.code), ([1, 2], 0))

    def test_the_stop_handler_ignores_sigterm_before_it_ends_the_loop(self):
        # review 1 MINOR 2: a second SIGTERM between the handler and the save must find SIGTERM already ignored
        import signal
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))
        signal.signal(signal.SIGTERM, cli._stop)
        with self.assertRaises(SystemExit) as end:
            cli._stop(signal.SIGTERM, None)
        self.assertEqual((signal.getsignal(signal.SIGTERM), end.exception.code), (signal.SIG_IGN, 0))

    def test_any_other_exit_from_the_loop_still_saves(self):
        import os
        import signal
        from argparse import Namespace
        from unittest import mock
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))
        fake, during = mock.Mock(), []
        fake.save_on_stop.side_effect = lambda: during.append(signal.getsignal(signal.SIGTERM))
        with mock.patch.dict(os.environ, {"AIM_STATE": str(temp_dir(self))}), \
                mock.patch.object(cli, "Monitor", return_value=fake), mock.patch.object(cli, "log"), \
                mock.patch.object(cli, "run_loop", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            cli.cmd_run(Namespace(interval=60))
        self.assertEqual(during, [signal.SIG_IGN])  # nothing cuts this save short either


if __name__ == "__main__":
    unittest.main()
