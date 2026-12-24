import json
import os
import unittest
from pathlib import Path
from unittest import mock

from agent_io_monitor import store as store_mod
from agent_io_monitor.attribution import Tracker
from agent_io_monitor.service import Monitor
from agent_io_monitor.store import Store
from tests.helpers import proc, snap, temp_dir

MB = 1_000_000


class FakeWorld:
    def __init__(self):
        self.write = 0
        self.disk = 0
        self.sent = []
        self.ok = True

    def snapshot(self):
        return snap(proc(4242, 1, self.write, comm="agy", agent=True, cwd="/home/u/repo"))

    def disk_bytes(self):
        return self.disk

    def send(self, text):
        self.sent.append(text)
        return (True, None) if self.ok else (False, "exit 1: telegram error")


class DriveLineTest(unittest.TestCase):
    """AIM-28 O4: alerts carry the drive line, read at most once an hour."""

    def setUp(self):
        self.dir = temp_dir(self)
        self.w = FakeWorld()
        self.reads = 0
        self.line = "Drive (SMART): 3.8 TB written so far, 0% of its rated life used, spare 100%."

    def monitor(self, drive_fn):
        return Monitor(Store(self.dir), snapshot_fn=self.w.snapshot, disk_fn=self.w.disk_bytes, send_fn=self.w.send,
                       files_fn=lambda pid: [], limits={"repeat_s": 600}, drive_fn=drive_fn)

    def drive(self):
        self.reads += 1
        return self.line

    def run_minutes(self, m, n, start=1_765_800_000):
        for i in range(n + 1):
            self.w.write += 40 * MB if i else 0
            m.step(start + i * 60)

    def test_each_alert_carries_the_line_and_smart_is_read_once_an_hour(self):
        m = self.monitor(self.drive)
        self.run_minutes(m, 50)  # rate alerts at about minutes 15, 25, 35 and 45
        self.assertGreaterEqual(len(self.w.sent), 3)
        for text in self.w.sent:
            self.assertIn(self.line, text)
        self.assertEqual(self.reads, 1)
        self.run_minutes(m, 70, start=1_765_800_000 + 51 * 60)  # past an hour from the first read
        self.assertEqual(self.reads, 2)

    def test_the_cache_follows_the_steady_clock_and_rereads_when_it_goes_back(self):
        # at the cache's own seam: through step() a clock that goes back also resets the rate window, so no alert
        # would ask for the line
        m = self.monitor(self.drive)
        for mono, reads in ((1000.0, 1), (1000.0 + 3599, 1), (999.0, 2), (999.0 + 3600, 3)):
            self.assertEqual(m._drive_line(mono), self.line)
            self.assertEqual(self.reads, reads, mono)

    def test_a_raising_or_empty_reader_is_also_read_once_an_hour(self):
        calls = []

        def boom():
            calls.append(1)
            raise RuntimeError("bug")

        def empty():  # smartctl missing, or sudo refused
            calls.append(1)
            return None
        for fn in (boom, empty):
            with self.subTest(fn=fn.__name__):
                calls.clear()
                self.w, self.dir = FakeWorld(), temp_dir(self)  # earlier alerts would hold back repeats
                m = self.monitor(fn)
                self.run_minutes(m, 50)  # several alerts, each without the line
                self.assertGreaterEqual(len(self.w.sent), 3)
                self.assertEqual(len(calls), 1)
                self.run_minutes(m, 70, start=1_765_800_000 + 51 * 60)  # past an hour from the first read
                self.assertEqual(len(calls), 2)

    def test_a_failing_reader_leaves_the_line_out_and_still_sends(self):
        def boom():
            raise RuntimeError("bug")
        m = self.monitor(boom)
        self.run_minutes(m, 16)
        self.assertEqual(len(self.w.sent), 1)
        self.assertNotIn("Drive (SMART)", self.w.sent[0])

    def test_no_reader_no_line(self):
        m = self.monitor(None)
        self.run_minutes(m, 16)
        self.assertEqual(len(self.w.sent), 1)
        self.assertNotIn("Drive (SMART)", self.w.sent[0])

    def test_the_daily_alert_carries_the_line(self):
        m = Monitor(Store(self.dir), snapshot_fn=self.w.snapshot, disk_fn=self.w.disk_bytes, send_fn=self.w.send,
                    files_fn=lambda pid: [], limits={"daily_limit": 100 * MB, "threshold_bph": 1e15},
                    drive_fn=self.drive)
        self.run_minutes(m, 4)
        self.assertEqual(len(self.w.sent), 1)
        self.assertIn("agents wrote", self.w.sent[0])
        self.assertEqual(self.w.sent[0].splitlines()[-1], self.line)


class MonitorTest(unittest.TestCase):
    def setUp(self):
        self.dir = temp_dir(self)
        self.w = FakeWorld()
        self.m = Monitor(Store(self.dir), snapshot_fn=self.w.snapshot, disk_fn=self.w.disk_bytes,
                         send_fn=self.w.send, files_fn=lambda pid: [("/home/u/.gemini/task.log", 900_000_000)])

    def run_minutes(self, n, mb_per_min, start=1_765_800_000):
        for i in range(n + 1):  # first step is the baseline
            self.w.write += mb_per_min * MB if i else 0
            self.w.disk += 2 * mb_per_min * MB if i else 0
            self.m.step(start + i * 60)

    def alerts(self):
        p = self.dir / "alerts.jsonl"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

    def test_runaway_agent_alerts_within_two_minutes_of_the_window_filling(self):
        self.run_minutes(15, 40)
        self.assertEqual(len(self.w.sent), 1)
        self.assertIn("agy", self.w.sent[0])
        self.assertIn("/home/u/.gemini/task.log", self.w.sent[0])
        self.assertEqual([a["sent"] for a in self.alerts()], [True])

    def test_wall_clock_step_back_does_not_delay_the_alert(self):
        start = 1_765_800_000
        for i in range(16):
            self.w.write += 40 * MB if i else 0
            wall = start + i * 60 - (3600 if i >= 10 else 0)
            self.m.step(wall, mono=1000.0 + i * 60)
            if i == 14:
                self.assertEqual(self.w.sent, [])
        self.assertEqual(len(self.w.sent), 1)

    def test_failed_send_is_logged_and_retried_while_condition_holds(self):
        self.w.ok = False
        self.run_minutes(17, 40)
        self.assertEqual(len(self.w.sent), 3)
        self.assertEqual([a["sent"] for a in self.alerts()], [False, False, False])
        self.assertTrue(all(a["error"] for a in self.alerts()))

    def test_samples_are_logged_without_command_lines(self):
        self.run_minutes(2, 1)
        files = list(self.dir.glob("samples-*.jsonl"))
        self.assertEqual(len(files), 1)
        rows = [json.loads(x) for x in files[0].read_text().splitlines()]
        self.assertEqual(len(rows), 2)  # baseline writes nothing
        s = rows[0]["sessions"][0]
        self.assertEqual(set(s), {"agent", "pid", "start", "cwd", "self", "children"})
        self.assertEqual(rows[0]["disk"], 2 * MB)

    def test_incomplete_snapshot_skips_the_sample(self):
        from agent_io_monitor import procfs
        self.run_minutes(2, 1)
        real = self.m.snapshot_fn

        def broken():
            raise procfs.SnapshotError(24, "Too many open files")
        self.m.snapshot_fn = broken
        self.m.step(1_765_800_000 + 180)
        self.m.snapshot_fn = real
        self.w.write += 3 * MB
        self.m.step(1_765_800_000 + 240)
        rows = [json.loads(x) for f in self.dir.glob("samples-*.jsonl") for x in f.read_text().splitlines()]
        self.assertEqual([r["sessions"][0]["self"] for r in rows], [1 * MB, 1 * MB, 3 * MB])

    def test_store_failure_does_not_stop_sampling(self):
        m = Monitor(Store(Path("/proc/agent-io-monitor-cannot-write")), snapshot_fn=self.w.snapshot,
                    disk_fn=self.w.disk_bytes, send_fn=self.w.send, files_fn=lambda pid: [])
        for i in range(17):
            self.w.write += 40 * MB
            m.step(1_765_800_000 + i * 60)
        self.assertEqual(len(self.w.sent), 1)

    def test_restart_does_not_resend_alerts(self):
        self.run_minutes(15, 40)
        self.assertEqual(len(self.w.sent), 1)
        m2 = Monitor(Store(self.dir), snapshot_fn=self.w.snapshot, disk_fn=self.w.disk_bytes,
                     send_fn=self.w.send, files_fn=lambda pid: [])
        for i in range(20):
            self.w.write += 40 * MB
            m2.step(1_765_800_000 + 2000 + i * 60)
        self.assertEqual(len(self.w.sent), 1)

    def test_daily_total_is_read_from_the_log_on_start(self):
        t0 = 1_765_800_000
        Store(self.dir).append_sample(t0 - 60, 0, [{"agent": "codex", "pid": 1, "start": 1, "cwd": "/",
                                                    "self": 49_990 * MB, "children": 0}])
        m = Monitor(Store(self.dir), snapshot_fn=self.w.snapshot, disk_fn=self.w.disk_bytes,
                    send_fn=self.w.send, files_fn=lambda pid: [])
        m.step(t0)
        self.w.write += 20 * MB
        m.step(t0 + 60)
        self.assertEqual(len(self.w.sent), 1)
        self.assertIn("codex", self.w.sent[0])
        self.assertEqual([a["rule"] for a in self.alerts()], ["daily"])

    def test_corrupt_log_does_not_stop_sampling(self):
        (self.dir / "alerts.jsonl").write_bytes(b'\xff\xfe{"t": [\n')
        (self.dir / "samples-2026-13-45.jsonl").write_text("{")
        self.run_minutes(15, 40)
        self.assertEqual(len(self.w.sent), 1)

    def test_undecodable_folder_name_does_not_lose_samples(self):
        self.w.snapshot = lambda: snap(proc(4242, 1, self.w.write, comm="agy", agent=True, cwd="/r\udcffepo"))
        self.m.snapshot_fn = self.w.snapshot
        self.run_minutes(3, 1)
        rows = [json.loads(x) for f in self.dir.glob("samples-*.jsonl") for x in f.read_text().splitlines()]
        self.assertEqual(len(rows), 3)

    def test_restart_does_not_resend_the_daily_alert(self):
        t0 = 1_765_800_000
        Store(self.dir).append_sample(t0 - 60, 0, [{"agent": "codex", "pid": 1, "start": 1, "cwd": "/",
                                                    "self": 49_990 * MB, "children": 0}])
        m = Monitor(Store(self.dir), snapshot_fn=self.w.snapshot, disk_fn=self.w.disk_bytes,
                    send_fn=self.w.send, files_fn=lambda pid: [])
        m.step(t0)
        self.w.write += 20 * MB
        m.step(t0 + 60)
        self.assertEqual(len(self.w.sent), 1)
        m2 = Monitor(Store(self.dir), snapshot_fn=self.w.snapshot, disk_fn=self.w.disk_bytes,
                     send_fn=self.w.send, files_fn=lambda pid: [])
        for i in range(3):
            self.w.write += 1 * MB
            m2.step(t0 + 120 + i * 60)
        self.assertEqual(len(self.w.sent), 1)


def group(p, sid):
    return p.__class__(**{**p.__dict__, "pgid": sid, "sid": sid})


class SessionStateTest(unittest.TestCase):
    """AIM-3: what each session id has held survives a restart in the same boot, not a reboot."""
    T0 = 1_765_800_000

    def setUp(self):
        self.dir = temp_dir(self)
        self.procs = []

    def monitor(self, boot="boot-a", **kw):
        return Monitor(Store(self.dir), snapshot_fn=lambda: snap(*self.procs), disk_fn=lambda: 0,
                       send_fn=lambda text: (True, None), files_fn=lambda pid: [], boot_fn=lambda: boot, **kw)

    def children(self, agent, pid, since):
        rows = [json.loads(x) for f in self.dir.glob("samples-*.jsonl") for x in f.read_text().splitlines()]
        return sum(r["children"] for row in rows if row["t"] >= since for r in row["sessions"]
                   if (r["agent"], r["pid"]) == (agent, pid))

    def mixed_before_restart(self, m):
        # claude 100; its shell 200 leads session 200 and runs codex 300 there; codex leaves a detached
        # process 400 in session 200 and exits
        claude, shell = proc(100, 1, comm="claude", agent=True), group(proc(200, 100), 200)
        self.procs = [claude, shell, group(proc(300, 200, comm="codex", agent=True), 200)]
        m.step(self.T0)
        m.step(self.T0 + 60)
        self.procs = [claude, shell, group(proc(400, 1, 1 * MB), 200)]
        m.step(self.T0 + 120)

    def test_mixed_session_id_stays_mixed_after_a_restart(self):
        self.mixed_before_restart(self.monitor())
        m2 = self.monitor()
        m2.step(self.T0 + 300)
        self.procs[2] = group(proc(400, 1, 3001 * MB), 200)
        m2.step(self.T0 + 360)
        self.assertEqual(self.children("claude", 100, self.T0 + 300), 0)

    def test_session_id_history_is_kept_over_a_restart(self):
        # terminal shell 200 leads session 200 and runs codex 300; while the service restarts, codex leaves a
        # detached process 400 and exits and the shell execs claude
        self.procs = [group(proc(200, 1), 200), group(proc(300, 200, comm="codex", agent=True), 200)]
        m = self.monitor()
        m.step(self.T0)
        m.step(self.T0 + 60)
        self.procs = [group(proc(200, 1, comm="claude", agent=True), 200), group(proc(400, 1, 1 * MB), 200)]
        m2 = self.monitor()
        m2.step(self.T0 + 300)
        self.procs[1] = group(proc(400, 1, 3001 * MB), 200)
        m2.step(self.T0 + 360)
        self.assertEqual(self.children("claude", 200, self.T0 + 300), 0)

    def test_a_reboot_forgets_the_stored_session_ids(self):
        # after a reboot pid 200 leads a fresh claude shell whose `nohup job &` 400 stays in session 200
        self.mixed_before_restart(self.monitor(boot="boot-a"))
        m2 = self.monitor(boot="boot-b")
        claude = proc(100, 1, comm="claude", agent=True)
        self.procs = [claude, group(proc(200, 100), 200)]
        m2.step(self.T0 + 300)
        self.procs = [claude, group(proc(400, 1, 1 * MB), 200)]
        m2.step(self.T0 + 360)
        self.procs = [claude, group(proc(400, 1, 5 * MB), 200)]
        m2.step(self.T0 + 420)
        self.assertEqual(self.children("claude", 100, self.T0 + 300), 5 * MB)

    def test_same_boot_restart_still_lets_a_job_join_an_unmixed_session_id(self):
        # claude's shell 200 leads session 200 (one agent only); after a restart it runs `nohup job &` and exits
        claude, shell = proc(100, 1, comm="claude", agent=True), group(proc(200, 100), 200)
        self.procs = [claude, shell]
        m = self.monitor()
        m.step(self.T0)
        m.step(self.T0 + 60)
        m2 = self.monitor()
        m2.step(self.T0 + 300)
        self.procs = [claude, group(proc(400, 1, 1 * MB), 200)]
        m2.step(self.T0 + 360)
        self.procs = [claude, group(proc(400, 1, 5 * MB), 200)]
        m2.step(self.T0 + 420)
        self.assertEqual(self.children("claude", 100, self.T0 + 300), 5 * MB)

    def test_the_state_file_holds_only_the_boot_and_the_agent_sessions_per_live_session_id(self):
        self.mixed_before_restart(self.monitor())
        data = json.loads((self.dir / "sessions.json").read_text())
        self.assertEqual(data, {"boot": "boot-a", "seen": {"0": [["claude", 100, 1000]],
                                                           "200": [["claude", 100, 1000], ["codex", 300, 3000]]}})

    def test_stored_session_ids_no_longer_alive_are_dropped_at_the_first_sample(self):
        self.mixed_before_restart(self.monitor())
        self.procs = [proc(100, 1, comm="claude", agent=True)]
        self.monitor().step(self.T0 + 300)
        self.assertEqual(json.loads((self.dir / "sessions.json").read_text())["seen"], {"0": [["claude", 100, 1000]]})

    def test_session_id_reused_while_the_monitor_was_stopped_credits_no_old_agent(self):
        # session 200 held only claude's shell; while stopped it ended and pid 200 now leads a stranger's
        # session holding 5100
        self.procs = [proc(100, 1, comm="claude", agent=True), group(proc(200, 100), 200)]
        m = self.monitor()
        m.step(self.T0)
        m.step(self.T0 + 60)
        claude = proc(100, 1, comm="claude", agent=True)
        self.procs = [claude, group(proc(200, 1, start=90000), 200), group(proc(5100, 200, 1 * MB, start=90001), 200)]
        m2 = self.monitor()
        m2.step(self.T0 + 300)
        self.procs[2] = group(proc(5100, 200, 9 * MB, start=90001), 200)
        m2.step(self.T0 + 360)
        self.assertEqual(self.children("claude", 100, self.T0 + 300), 0)

    def test_a_malformed_state_file_starts_empty_with_one_warning(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "sessions.json").write_text("{not json")
        self.procs = [proc(100, 1, comm="claude", agent=True)]
        with mock.patch("agent_io_monitor.service.log") as log:
            m = self.monitor()
            for i in range(3):
                m.step(self.T0 + i * 60)
        self.assertEqual(log.call_count, 1)
        self.assertEqual(json.loads((self.dir / "sessions.json").read_text())["boot"], "boot-a")

    def test_an_unreadable_state_file_starts_empty_with_one_warning(self):
        self.procs = [proc(100, 1, comm="claude", agent=True)]
        denied = mock.Mock(side_effect=PermissionError(13, "Permission denied"))
        with mock.patch.object(Store, "load_sessions", denied), mock.patch("agent_io_monitor.service.log") as log:
            m = self.monitor()
            for i in range(10):
                m.step(self.T0 + i * 60)
        self.assertEqual(log.call_count, 1)
        self.assertEqual(json.loads((self.dir / "sessions.json").read_text())["boot"], "boot-a")

    def test_an_unknown_boot_keeps_nothing_and_warns_once(self):
        self.procs = [proc(100, 1, comm="claude", agent=True)]
        with mock.patch("agent_io_monitor.service.log") as log:
            m = self.monitor(boot=None)
            for i in range(3):
                m.step(self.T0 + i * 60)
        self.assertEqual(log.call_count, 1)
        self.assertFalse((self.dir / "sessions.json").exists())
        self.assertEqual(len(list(self.dir.glob("samples-*.jsonl"))), 1)

    def test_a_failing_save_warns_once_until_a_save_succeeds(self):
        fail = [True]
        real = Store.save_sessions

        def save(store, data):
            if fail[0]:
                raise OSError(28, "No space left on device")
            return real(store, data)
        claude = proc(100, 1, comm="claude", agent=True)
        self.procs = [claude, group(proc(200, 100), 200)]
        with mock.patch.object(Store, "save_sessions", save), mock.patch("agent_io_monitor.service.log") as log:
            m = self.monitor()
            for i in range(3):
                m.step(self.T0 + i * 60)
            fail[0] = False
            m.step(self.T0 + 180)
            fail[0] = True
            self.procs.append(group(proc(600, 100), 600))
            for i in range(4, 7):
                m.step(self.T0 + i * 60)
        self.assertEqual(log.call_count, 2)
        self.assertEqual(len(list(self.dir.glob("samples-*.jsonl"))), 1)

    def counter_monitor(self, marks, **kw):
        """A monitor whose kernel pid counter has handed out pids up to marks[i][0] when the i-th listing begins and
        up to marks[i][1] when it ends (later reads may show the next listing's start), however often it is
        read. marks[i] None: that listing fails."""
        from agent_io_monitor import procfs
        state = {"pid": None, "i": 0}

        def listing():
            mark = marks[state["i"]]
            state["i"] += 1
            if mark is None:
                raise procfs.SnapshotError("listing failed")
            state["pid"] = mark[1]
            return snap(*self.procs)

        def last_pid():
            if state["pid"] is None or state["i"] < len(marks) and marks[state["i"]] is not None \
                    and state["pid"] < marks[state["i"]][0]:
                state["pid"] = marks[state["i"]][0]
            return state["pid"]
        return Monitor(Store(self.dir), snapshot_fn=listing, disk_fn=lambda: 0, send_fn=lambda text: (True, None),
                       files_fn=lambda pid: [], boot_fn=lambda: "boot-a", last_pid_fn=last_pid, **kw)

    def reused_during_a_listing(self, marks):
        # claude's shell 5000 leads session 5000 and exits; pid 5000 is handed out again and leads a stranger's
        # session holding 5100
        m = self.counter_monitor(marks)
        claude = proc(100, 1, comm="claude", agent=True)
        self.procs = [claude, group(proc(5000, 100), 5000)]
        m.step(self.T0)
        self.procs = [claude, group(proc(5100, 1, 1 * MB, start=90000), 5000)]
        for i in range(1, len(marks)):
            self.procs[1] = group(proc(5100, 1, (1 + 1000 * i) * MB, start=90000), 5000)
            m.step(self.T0 + 60 * i)
        return self.children("claude", 100, self.T0)

    def test_each_update_covers_the_pids_handed_out_since_the_last_listing_began(self):
        # 5000 is handed out while the first listing runs, after it saw the old session 5000
        self.assertEqual(self.reused_during_a_listing([(4990, 5000), (5001, 5050), (5051, 5060)]), 0)

    def test_each_update_covers_the_pids_handed_out_during_its_own_listing(self):
        self.assertEqual(self.reused_during_a_listing([(4000, 4001), (4002, 5050), (5051, 5060)]), 0)

    def test_a_skipped_listing_keeps_the_old_pid_mark(self):
        # 5000 is handed out while the first listing runs; the second listing fails
        self.assertEqual(self.reused_during_a_listing([(4990, 5000), None, (5001, 5050), (5051, 5060)]), 0)

    def test_the_state_file_is_written_only_when_it_changes(self):
        self.procs = [proc(100, 1, comm="claude", agent=True), group(proc(200, 100), 200)]
        real, calls = Store.save_sessions, []

        def save(store, data):
            calls.append(data)
            return real(store, data)
        with mock.patch.object(Store, "save_sessions", save):
            m = self.monitor()
            for i in range(5):
                m.step(self.T0 + i * 60)
            self.procs.append(group(proc(600, 100), 600))
            m.step(self.T0 + 300)
        self.assertEqual(len(calls), 2)

    def test_a_state_file_with_odd_keys_starts_empty_without_losing_a_sample(self):
        for seen in ('{"\u00b2": [["claude", 1, 2]]}', '{"%s": [["claude", 1, 2]]}' % ("9" * 4400),
                     '{"5": ' + "[" * 100_000 + "]" * 100_000 + "}"):
            with self.subTest(seen=seen[:20]):
                self.dir = temp_dir(self)
                (self.dir / "sessions.json").write_text('{"boot": "boot-a", "seen": %s}' % seen)
                self.procs = [proc(100, 1, 1 * MB, comm="claude", agent=True)]
                with mock.patch("agent_io_monitor.service.log") as log:
                    m = self.monitor()
                    m.step(self.T0)
                    self.procs = [proc(100, 1, 2 * MB, comm="claude", agent=True)]
                    m.step(self.T0 + 60)
                self.assertEqual(log.call_count, 1)
                rows = [json.loads(x) for f in self.dir.glob("samples-*.jsonl") for x in f.read_text().splitlines()]
                self.assertEqual(len(rows), 1)

    def test_a_failed_read_of_the_pid_counter_keeps_the_old_mark(self):
        # the counter cannot be read before the second listing; during that listing, after it saw claude's
        # shell 5000, the shell exits and pid 5000 is handed out again to a stranger's session holding 5100
        m = self.counter_monitor([(4000, 4001), (4002, 5010), (5011, 5050), (5051, 5060)])
        reads = {"n": 0}
        real = m.last_pid_fn

        def flaky():
            reads["n"] += 1
            return None if reads["n"] == 3 else real()
        m.last_pid_fn = flaky
        claude, shell = proc(100, 1, comm="claude", agent=True), group(proc(5000, 100), 5000)
        self.procs = [claude, shell]
        m.step(self.T0)
        m.step(self.T0 + 60)
        for i in (2, 3):
            self.procs = [claude, group(proc(5100, 1, (1 + 1000 * i) * MB, start=90000), 5000)]
            m.step(self.T0 + 60 * i)
        self.assertEqual(self.children("claude", 100, self.T0), 0)

    def test_a_failed_read_of_the_pid_counter_after_a_listing_treats_every_id_as_possibly_reused(self):
        # the counter cannot be read after the second listing; the shell 5000 is gone and 5100 is new
        m = self.counter_monitor([(4000, 4001), (4002, 4100), (4101, 4200), (4201, 4300)])
        reads = {"n": 0}
        real = m.last_pid_fn

        def flaky():
            reads["n"] += 1
            return None if reads["n"] == 4 else real()
        m.last_pid_fn = flaky
        claude = proc(100, 1, comm="claude", agent=True)
        self.procs = [claude, group(proc(5000, 100), 5000)]
        m.step(self.T0)
        for i in (1, 2, 3):
            self.procs = [claude, group(proc(5100, 1, (1 + 1000 * i) * MB, start=90000), 5000)]
            m.step(self.T0 + 60 * i)
        self.assertEqual(self.children("claude", 100, self.T0), 0)

    def test_a_pid_counter_that_never_reads_changes_nothing(self):
        # `nohup job &` 400 of claude's shell 200 still joins when the counter cannot be read at all
        m = self.monitor(last_pid_fn=lambda: None)
        claude = proc(100, 1, comm="claude", agent=True)
        self.procs = [claude, group(proc(200, 100), 200)]
        with mock.patch("agent_io_monitor.service.log"):
            m.step(self.T0)
            self.procs = [claude, group(proc(400, 1, 1 * MB), 200)]
            m.step(self.T0 + 60)
            self.procs = [claude, group(proc(400, 1, 5 * MB), 200)]
            m.step(self.T0 + 120)
        self.assertEqual(self.children("claude", 100, self.T0), 5 * MB)

    def test_the_service_rechecks_held_ids_after_the_listing(self):
        # claude's shell 5000 has a member 4999 in session 5000; during the next listing 4999 is listed, then
        # exits, pid 5000 is handed out again and the stranger 5100 is listed; the re-check finds 4999 gone
        m = self.counter_monitor([(4000, 4001), (4990, 5200), (5201, 5300)], recheck_fn=lambda pid, start, sid: False)
        claude, member = proc(100, 1, comm="claude", agent=True), group(proc(4999, 5000), 5000)
        self.procs = [claude, group(proc(5000, 100), 5000), member]
        m.step(self.T0)
        self.procs = [claude, member, group(proc(5100, 1, 1 * MB, start=90000), 5000)]
        m.step(self.T0 + 60)
        self.procs = [claude, group(proc(5100, 1, 2001 * MB, start=90000), 5000)]
        m.step(self.T0 + 120)
        self.assertEqual(self.children("claude", 100, self.T0), 0)

    def test_the_service_passes_the_tick_read_before_the_listing(self):
        # AIM-5: claude starts shell 5000 (own session) with a job 5001; the shell exits between the listing and
        # the re-check, the job still holds session 5000; a later detached 5002 there joins claude
        calls = []
        ticks = iter([40000, 60000, 160000, 166000])

        def ticks_fn():
            calls.append("ticks")
            return next(ticks)
        m = self.counter_monitor([(4000, 4001), (4990, 5100), (5101, 5110), (5111, 5112)],
                                 recheck_fn=lambda pid, start, sid: pid == 5001, ticks_fn=ticks_fn)
        real = m.snapshot_fn

        def listing():
            calls.append("list")
            return real()
        m.snapshot_fn = listing
        claude = proc(100, 1, comm="claude", agent=True)
        self.procs = [claude]
        m.step(self.T0)
        self.procs = [claude, group(proc(5000, 100, start=50000), 5000), group(proc(5001, 5000, start=50010), 5000)]
        m.step(self.T0 + 60)
        job = group(proc(5001, 1, start=50010), 5000)
        self.procs = [claude, job, group(proc(5002, 1, 1 * MB, start=150010), 5000)]
        m.step(self.T0 + 120)
        self.procs = [claude, job, group(proc(5002, 1, 4 * MB, start=150010), 5000)]
        m.step(self.T0 + 180)
        self.assertEqual(self.children("claude", 100, self.T0 + 180), 3 * MB)
        self.assertEqual(calls[:2], ["ticks", "list"])

    def test_a_failed_tick_read_keeps_only_the_leader_itself(self):
        # the same, but the clock cannot be read: the job does not keep the gone shell's id
        m = self.counter_monitor([(4000, 4001), (4990, 5100), (5101, 5110), (5111, 5112)],
                                 recheck_fn=lambda pid, start, sid: pid == 5001, ticks_fn=lambda: None)
        claude = proc(100, 1, comm="claude", agent=True)
        self.procs = [claude]
        m.step(self.T0)
        self.procs = [claude, group(proc(5000, 100, start=50000), 5000), group(proc(5001, 5000, start=50010), 5000)]
        m.step(self.T0 + 60)
        job = group(proc(5001, 1, start=50010), 5000)
        self.procs = [claude, job, group(proc(5002, 1, 1 * MB, start=150010), 5000)]
        m.step(self.T0 + 120)
        self.procs = [claude, job, group(proc(5002, 1, 4 * MB, start=150010), 5000)]
        m.step(self.T0 + 180)
        self.assertEqual(self.children("claude", 100, self.T0 + 180), 0)

    def test_the_range_after_a_failed_read_still_covers_the_interval(self):
        # claude's shell 4150 leads session 4150; the counter cannot be read after the third listing; the shell
        # then exits and pid 4150 is handed out again to a stranger's session holding 5100
        m = self.counter_monitor([(4000, 4001), (4002, 4100), (4101, 4120), (4201, 4300), (4301, 4400)])
        reads = {"n": 0}
        real = m.last_pid_fn

        def flaky():
            reads["n"] += 1
            return None if reads["n"] == 6 else real()
        m.last_pid_fn = flaky
        claude, shell = proc(100, 1, comm="claude", agent=True), group(proc(4150, 100), 4150)
        self.procs = [claude, shell]
        for i in (0, 1, 2):
            m.step(self.T0 + 60 * i)
        for i in (3, 4):
            self.procs = [claude, group(proc(5100, 1, (1 + 1000 * i) * MB, start=90000), 4150)]
            m.step(self.T0 + 60 * i)
        self.assertEqual(self.children("claude", 100, self.T0), 0)

    def test_the_service_passes_the_range_handed_out_during_the_listing(self):
        # claude's new member 5000 started before the listing began and exits right after it; its child 5150 is
        # counted from that sample on, since pid 5000 was not handed out during the listing
        m = self.counter_monitor([(4000, 4001), (5100, 5200), (5201, 5300)],
                                 recheck_fn=lambda pid, start, sid: pid != 5000)
        claude = proc(100, 1, comm="claude", agent=True)
        self.procs = [claude]
        m.step(self.T0)
        member, child = group(proc(5000, 100, start=50000), 100), group(proc(5150, 5000, 1 * MB, start=96010), 100)
        self.procs = [claude, member, child]
        m.step(self.T0 + 60)
        self.procs = [claude, group(proc(5150, 1, 2001 * MB, start=96010), 100)]
        m.step(self.T0 + 120)
        self.assertEqual(self.children("claude", 100, self.T0), 2001 * MB)

    def test_a_failed_read_before_the_listing_puts_every_pid_since_the_last_sample_in_doubt(self):
        # the same, but the counter cannot be read before the second listing: pid 5000 may have been handed out
        # during it, so 5150 waits a sample and joins through claude's session id at the next one
        m = self.counter_monitor([(4990, 4991), (5100, 5200), (5201, 5300)],
                                 recheck_fn=lambda pid, start, sid: pid != 5000)
        reads = {"n": 0}
        real = m.last_pid_fn

        def flaky():
            reads["n"] += 1
            return None if reads["n"] == 3 else real()
        m.last_pid_fn = flaky
        claude = group(proc(100, 1, comm="claude", agent=True), 100)  # leads session 100
        self.procs = [claude]
        with mock.patch("agent_io_monitor.service.log"):
            m.step(self.T0)
            member, child = group(proc(5000, 100, start=50000), 100), group(proc(5150, 5000, 1 * MB, start=96010), 100)
            self.procs = [claude, member, child]
            m.step(self.T0 + 60)
            self.procs = [claude, group(proc(5150, 1, 2001 * MB, start=96010), 100)]
            m.step(self.T0 + 120)
        self.assertEqual(self.children("claude", 100, self.T0), 2000 * MB)


class RestartListingTest(unittest.TestCase):
    """AIM-10: the last listing is saved at a clean stop and stands in for the earlier sample after the start."""
    T0 = 1_765_800_000

    def setUp(self):
        self.dir = temp_dir(self)
        self.procs = []

    def monitor(self, boot="boot-a", snapshot_fn=None):
        return Monitor(Store(self.dir), snapshot_fn=snapshot_fn or (lambda: snap(*self.procs)), disk_fn=lambda: 0,
                       send_fn=lambda text: (True, None), files_fn=lambda pid: [], boot_fn=lambda: boot)

    def state(self):
        return json.loads((self.dir / "sessions.json").read_text())

    def bytes_of(self, agent, pid, since):
        rows = [json.loads(x) for f in self.dir.glob("samples-*.jsonl") for x in f.read_text().splitlines()]
        return sum(r["self"] + r["children"] for row in rows if row["t"] >= since for r in row["sessions"]
                   if (r["agent"], r["pid"]) == (agent, pid))

    def before_the_stop(self):
        # codex 2 leads session 2; its shell 4 runs 3 there; the shell exits
        init, codex = group(proc(1, 0, start=0), 1), group(proc(2, 1, comm="codex", agent=True, start=1000), 2)
        self.procs = [init, codex, group(proc(4, 2, start=1004), 2), group(proc(3, 4, start=1006), 2)]
        m = self.monitor()
        m.step(self.T0)
        self.procs = [init, codex, group(proc(3, 1, start=1006), 2)]
        m.step(self.T0 + 60)
        return m, init, codex

    def after_the_start(self, m2, init, codex):
        # meanwhile 3 has exec'd claude, left 8 in session 2 and called setsid()
        now_claude = group(proc(3, 1, comm="claude", agent=True, start=1006), 3)
        self.procs = [init, codex, now_claude, group(proc(8, 1, 1 * MB, start=1013), 2)]
        m2.step(self.T0 + 300)
        self.procs[3] = group(proc(8, 1, 2001 * MB, start=1013), 2)
        m2.step(self.T0 + 360)
        return self.bytes_of("codex", 2, self.T0 + 300)

    def test_a_clean_stop_keeps_the_earlier_id_over_the_restart(self):
        m, init, codex = self.before_the_stop()
        m.save_on_stop()
        self.assertEqual(self.after_the_start(self.monitor(), init, codex), 0)

    def test_the_stop_saves_the_last_listing_and_the_next_save_drops_it(self):
        m, init, codex = self.before_the_stop()
        m.save_on_stop()
        data = self.state()
        self.assertEqual(data["listed"], [[1, 0, 1], [2, 1000, 2], [3, 1006, 2]])
        self.assertEqual(os.stat(self.dir / "sessions.json").st_mode & 0o777, 0o600)
        m2 = self.monitor()
        self.after_the_start(m2, init, codex)
        self.assertNotIn("listed", self.state())
        self.assertEqual(self.state()["seen"]["2"], [["claude", 3, 1006], ["codex", 2, 1000]])

    def test_a_crash_keeps_nothing_but_the_history(self):
        _, init, codex = self.before_the_stop()
        self.assertNotIn("listed", self.state())
        self.assertEqual(self.after_the_start(self.monitor(), init, codex), 2000 * MB)

    def test_a_listing_from_another_boot_is_ignored(self):
        m, init, codex = self.before_the_stop()
        m.save_on_stop()
        self.assertEqual(self.after_the_start(self.monitor(boot="boot-b"), init, codex), 2000 * MB)

    def test_a_failed_first_listing_keeps_the_saved_one_for_the_next(self):
        from agent_io_monitor import procfs
        m, init, codex = self.before_the_stop()
        m.save_on_stop()
        calls = {"n": 0}

        def flaky():
            calls["n"] += 1
            if calls["n"] == 1:
                raise procfs.SnapshotError("listing failed")
            return snap(*self.procs)
        m2 = self.monitor(snapshot_fn=flaky)
        with mock.patch("agent_io_monitor.service.log"):
            m2.step(self.T0 + 240)
            self.assertEqual(self.after_the_start(m2, init, codex), 0)

    def test_a_stop_before_any_sample_keeps_the_saved_listing(self):
        m, init, codex = self.before_the_stop()
        m.save_on_stop()
        listed = self.state()["listed"]
        self.monitor().save_on_stop()  # started and stopped again before its first sample
        self.assertEqual(self.state()["listed"], listed)

    def test_without_a_boot_id_the_stop_writes_nothing(self):
        self.procs = [group(proc(1, 0, start=0), 1), group(proc(2, 1, comm="codex", agent=True, start=1000), 2)]
        m = self.monitor(boot=None)
        with mock.patch("agent_io_monitor.service.log"):
            m.step(self.T0)
        m.save_on_stop()
        self.assertFalse((self.dir / "sessions.json").exists())

    def test_a_stop_during_the_first_load_writes_nothing(self):
        # AIM-11: SIGTERM (SystemExit) while the state file is being loaded: the stop must not overwrite it with an
        # empty state
        for where in ("load_sessions", "restore"):
            with self.subTest(where=where):
                m, _, _ = self.before_the_stop()
                m.save_on_stop()
                before = (self.dir / "sessions.json").read_bytes()
                m2 = self.monitor()
                target = (Store, "load_sessions") if where == "load_sessions" else (Tracker, "restore")
                with mock.patch.object(*target, side_effect=SystemExit(0)), self.assertRaises(SystemExit):
                    m2.step(self.T0 + 300)
                m2.save_on_stop()
                self.assertEqual((self.dir / "sessions.json").read_bytes(), before)

    def test_a_load_whose_warning_fails_still_starts_empty_and_saves(self):
        # review 1 MINOR 4: a malformed file whose one warning cannot be written (log raises) must not leave the
        # service without a boot id, which would stop every save for the life of the process
        (self.dir / "sessions.json").write_text("not json")
        self.procs = [group(proc(1, 0, start=0), 1)]
        m = self.monitor()
        with mock.patch("agent_io_monitor.service.log", side_effect=[OSError("stderr gone"), None, None, None]):
            m.step(self.T0)
        self.assertEqual(self.state()["boot"], "boot-a")

    def test_a_stop_over_the_cap_saves_without_the_listing(self):
        # AIM-11: with the listing the file would pass the cap, so it is saved without it (one log line); a file
        # exactly at the cap is fine
        m, _, _ = self.before_the_stop()
        cap = len(Store.encode_sessions(m._session_data()))
        with mock.patch.object(store_mod, "MAX_SESSIONS_BYTES", cap), \
                mock.patch("agent_io_monitor.service.log") as log:
            m.save_on_stop()
        self.assertEqual((sorted(self.state()), log.call_count), (["boot", "seen"], 1))
        self.assertEqual(os.path.getsize(self.dir / "sessions.json"), cap)

    def test_a_stop_exactly_at_the_cap_keeps_the_listing(self):
        m, _, _ = self.before_the_stop()
        cap = len(Store.encode_sessions(m._session_data() | {"listed": m.tracker.listing()}))
        with mock.patch.object(store_mod, "MAX_SESSIONS_BYTES", cap), \
                mock.patch("agent_io_monitor.service.log") as log:
            m.save_on_stop()
        self.assertEqual((sorted(self.state()), log.call_count), (["boot", "listed", "seen"], 0))

    # AIM-12: a state whose seen alone is over the cap is trimmed to the lowest-numbered ids that fit
    IDS = [100, 9, 2000, 10, 2, 11, 1000]  # numeric order 2, 9, 10, 11, 100, 1000, 2000; string order differs

    def over_cap_monitor(self, listed=None):
        m = self.monitor()
        m.boot = "boot-a"
        m.tracker.restore({sid: {("codex", sid + 1, 1000 + sid)} for sid in self.IDS}, listed)
        return m

    @staticmethod
    def encoded_with(m, k):
        """Bytes of the state holding only the k lowest-numbered ids."""
        full = m._session_data()
        keep = sorted(full["seen"], key=int)[:k]
        return len(Store.encode_sessions({"boot": full["boot"], "seen": {sid: full["seen"][sid] for sid in keep}}))

    def assert_trimmed_to(self, m, cap, k):
        raw = (self.dir / "sessions.json").read_bytes()
        self.assertLessEqual(len(raw), cap)
        data = Store(self.dir).load_sessions()  # what the next start reads, with the cap still patched
        self.assertEqual(list(data["seen"]), [str(sid) for sid in sorted(self.IDS)[:k]])
        self.assertGreater(self.encoded_with(m, k + 1), cap)  # as many as fit: the next id would not

    def test_the_minute_save_over_the_cap_keeps_the_lowest_ids_that_fit(self):
        m = self.over_cap_monitor()
        for k in (3, 5):
            for cap, kept in ((self.encoded_with(m, k), k), (self.encoded_with(m, k) - 1, k - 1)):
                with self.subTest(cap=cap, kept=kept):
                    m.saved = None
                    with mock.patch.object(store_mod, "MAX_SESSIONS_BYTES", cap), \
                            mock.patch("agent_io_monitor.service.log"):
                        m._save_sessions()
                        self.assert_trimmed_to(m, cap, kept)

    def test_the_stop_save_over_the_cap_drops_the_listing_then_trims_the_ids(self):
        m = self.over_cap_monitor(listed=[[5, 1000, 2], [6, 1000, 9]])
        cap = self.encoded_with(m, 4)
        with mock.patch.object(store_mod, "MAX_SESSIONS_BYTES", cap), \
                mock.patch("agent_io_monitor.service.log") as log:
            m.save_on_stop()
            self.assert_trimmed_to(m, cap, 4)
            self.assertNotIn("listed", json.loads((self.dir / "sessions.json").read_text()))
        lines = [c.args[0] for c in log.call_args_list]
        self.assertEqual(len(lines), 2)
        self.assertIn("saved without it", lines[0])
        self.assertEqual(lines[1], f"session state over {cap} bytes: saved 4 of 7 session ids")

    def test_the_trim_is_logged_once_in_a_run(self):
        m = self.over_cap_monitor()
        cap = self.encoded_with(m, 3)
        with mock.patch.object(store_mod, "MAX_SESSIONS_BYTES", cap), \
                mock.patch("agent_io_monitor.service.log") as log:
            m._save_sessions()
            self.assertEqual([c.args[0] for c in log.call_args_list],
                             [f"session state over {cap} bytes: saved 3 of 7 session ids"])
            m.tracker.restore({sid: {("codex", sid + 1, 1000 + sid)} for sid in self.IDS + [3000]})  # still over
            m._save_sessions()
            self.assertEqual(log.call_count, 1)
            self.assert_trimmed_to(m, cap, 3)

    def test_a_state_that_stays_over_the_cap_is_not_written_again(self):
        m = self.over_cap_monitor()
        cap = self.encoded_with(m, 3)
        with mock.patch.object(store_mod, "MAX_SESSIONS_BYTES", cap), mock.patch("agent_io_monitor.service.log"), \
                mock.patch.object(Store, "save_sessions", autospec=True, side_effect=Store.save_sessions) as save:
            for _ in range(3):
                m._save_sessions()
            self.assertEqual(save.call_count, 1)
            self.assert_trimmed_to(m, cap, 3)

    def test_a_failed_save_at_stop_is_logged_once_and_does_not_raise(self):
        m, _, _ = self.before_the_stop()
        with mock.patch.object(Store, "save_sessions", side_effect=OSError("disk full")), \
                mock.patch("agent_io_monitor.service.log") as log:
            m.save_on_stop()
        self.assertEqual(log.call_count, 1)

    def test_an_old_state_file_without_the_listing_loads(self):
        _, init, codex = self.before_the_stop()
        (self.dir / "sessions.json").write_text(json.dumps({"boot": "boot-a", "seen": self.state()["seen"]}))
        with mock.patch("agent_io_monitor.service.log") as log:
            self.assertEqual(self.after_the_start(self.monitor(), init, codex), 2000 * MB)
        self.assertEqual(log.call_count, 0)

if __name__ == "__main__":
    unittest.main()
