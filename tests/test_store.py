import json
import os
import time
import unittest
from pathlib import Path
from unittest import mock

from agent_io_monitor import store as store_mod
from agent_io_monitor.store import Store
from tests.helpers import temp_dir

MB = 1_000_000


def local_ts(date, hour=12):
    return time.mktime(time.strptime(f"{date} {hour}", "%Y-%m-%d %H"))


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.dir = temp_dir(self)
        self.s = Store(self.dir)

    def row(self, agent, self_b, children, pid=1):
        return {"agent": agent, "pid": pid, "start": 10, "cwd": "/w", "self": self_b, "children": children}

    def test_samples_go_to_a_file_per_local_day_and_zero_rows_are_dropped(self):
        t = local_ts("2026-12-15")
        self.s.append_sample(t, 100 * MB, [self.row("claude", 1 * MB, 2 * MB), self.row("codex", 0, 0)])
        lines = (self.dir / "samples-2026-12-15.jsonl").read_text().splitlines()
        self.assertEqual(len(lines), 1)
        rec = json.loads(lines[0])
        self.assertEqual(rec["disk"], 100 * MB)
        self.assertEqual([r["agent"] for r in rec["sessions"]], ["claude"])

    def test_day_total_and_report(self):
        t = local_ts("2026-12-15")
        self.s.append_sample(t, 100 * MB, [self.row("claude", 1 * MB, 2 * MB)])
        self.s.append_sample(t + 60, 100 * MB, [self.row("claude", 1 * MB, 0), self.row("codex", 5 * MB, 0, pid=2)])
        self.assertEqual(self.s.day_total("2026-12-15"), 9 * MB)
        rep = self.s.report("2026-12-15")
        self.assertEqual(rep["agents"], {"claude": 4 * MB, "codex": 5 * MB})
        self.assertEqual(rep["disk"], 200 * MB)
        self.assertEqual(rep["samples"], 2)

    def test_report_for_missing_day_is_none(self):
        self.assertIsNone(self.s.report("1999-01-01"))
        self.assertEqual(self.s.day_total("1999-01-01"), 0)

    def test_torn_last_line_is_skipped(self):
        t = local_ts("2026-12-15")
        self.s.append_sample(t, 1, [self.row("claude", 1, 0)])
        with open(self.dir / "samples-2026-12-15.jsonl", "a") as f:
            f.write('{"t": 1, "disk"')
        self.assertEqual(self.s.day_total("2026-12-15"), 1)

    def test_corrupt_lines_and_names_are_skipped(self):
        t = local_ts("2026-12-15")
        self.s.append_sample(t, 1, [self.row("claude", 2, 0)])
        with open(self.dir / "samples-2026-12-15.jsonl", "ab") as f:
            f.write('{"t": 5, "sessions": [{"agent": "\u00e9'.encode()[:-1] + b"\n")  # torn inside a character
            f.write(b'[1, 2]\n{"t": "x"}\n{"t": 6, "sessions": [7]}\n{"t": 7, "sessions": "abc"}\n')
        (self.dir / "samples-2026-13-45.jsonl").write_text("")
        self.assertEqual(self.s.day_total("2026-12-15"), 2)
        self.assertEqual(self.s.report("2026-12-15")["samples"], 1)
        self.s.prune("2026-12-15")
        self.assertTrue((self.dir / "samples-2026-13-45.jsonl").exists())

    def test_sent_state_from_alert_log(self):
        self.s.append_alert({"t": 100, "rule": "rate", "agent": "agy", "pid": 4, "start": 9, "sent": True})
        self.s.append_alert({"t": 200, "rule": "rate", "agent": "agy", "pid": 4, "start": 9, "sent": False})
        self.s.append_alert({"t": 300, "rule": "daily", "day": "2026-12-15", "sent": True})
        self.s.append_alert({"t": 400, "rule": "daily", "day": "2026-12-16", "sent": False})
        with open(self.dir / "alerts.jsonl", "a") as f:
            f.write('{"rule": "rate", "sent": true}\n')
        self.assertEqual(self.s.sent_state(), ({("agy", 4, 9): 100.0}, {"2026-12-15"}))

    def test_alerts_are_appended(self):
        self.s.append_alert({"rule": "rate", "sent": False, "error": "exit 1"})
        self.s.append_alert({"rule": "rate", "sent": True, "error": None})
        rows = [json.loads(x) for x in (self.dir / "alerts.jsonl").read_text().splitlines()]
        self.assertEqual([r["sent"] for r in rows], [False, True])

    def test_prune_keeps_thirty_days(self):
        for name in ("samples-2026-11-14.jsonl", "samples-2026-11-15.jsonl", "samples-2026-12-15.jsonl", "notes.txt"):
            (self.dir / name).write_text("")
        self.s.prune("2026-12-15", keep_days=30)
        self.assertEqual(sorted(os.listdir(self.dir)),
                         ["notes.txt", "samples-2026-11-15.jsonl", "samples-2026-12-15.jsonl"])

    def test_unwritable_folder_raises_oserror_for_the_caller(self):
        s = Store(Path("/proc/agent-io-monitor-cannot-write"))
        with self.assertRaises(OSError):
            s.append_sample(local_ts("2026-12-15"), 1, [self.row("claude", 1, 0)])


class SessionStateStoreTest(unittest.TestCase):
    def setUp(self):
        self.dir = temp_dir(self) / "state"
        self.s = Store(self.dir)

    def test_session_state_round_trips_and_only_the_owner_can_read_it(self):
        data = {"boot": "b-1", "seen": {"5000": [["claude", 4999, 123456]]}}
        self.s.save_sessions(data)
        self.assertEqual(self.s.load_sessions(), data)
        self.assertEqual(os.stat(self.dir / "sessions.json").st_mode & 0o777, 0o600)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["sessions.json"])

    def test_missing_session_state_is_none_and_a_malformed_one_raises(self):
        self.assertIsNone(self.s.load_sessions())
        self.dir.mkdir(parents=True)
        for text in ("{not json", "[1, 2]", '{"boot": "b"}', '{"boot": "b", "seen": {"x": [["claude", 1, 2]]}}',
                     '{"boot": "b", "seen": {"5": [["claude", "1", 2]]}}'):
            with self.subTest(text=text):
                (self.dir / "sessions.json").write_text(text)
                with self.assertRaises(ValueError):
                    self.s.load_sessions()

    def test_session_state_with_the_last_listing_round_trips(self):
        data = {"boot": "b-1", "seen": {}, "listed": [[1, 0, 1], [4999, 123456, 5000]]}
        self.s.save_sessions(data)
        self.assertEqual(self.s.load_sessions(), data)

    def test_a_malformed_last_listing_makes_the_state_malformed(self):
        self.dir.mkdir(parents=True)
        for listed in ('{}', '[[1, 2]]', '[[1, 2, 3, 4]]', '[[1, "2", 3]]', '[[1, 2.0, 3]]', '[[true, 2, 3]]', '[7]'):
            with self.subTest(listed=listed):
                (self.dir / "sessions.json").write_text('{"boot": "b", "seen": {}, "listed": %s}' % listed)
                with self.assertRaises(ValueError):
                    self.s.load_sessions()

    def write_padded(self, size):
        self.dir.mkdir(parents=True, exist_ok=True)
        text = '{"boot": "b", "seen": {}, "listed": [[1, 2, 3]]}'
        (self.dir / "sessions.json").write_text(text + " " * (size - len(text)))

    def test_state_file_cap_is_four_mebibytes(self):
        self.assertEqual(store_mod.MAX_SESSIONS_BYTES, 4 * 1024 * 1024)

    def test_a_state_file_at_the_cap_loads(self):
        self.write_padded(4 * 1024 * 1024)
        self.assertEqual(self.s.load_sessions()["listed"], [[1, 2, 3]])

    def test_a_state_file_over_the_cap_is_refused_unparsed(self):
        # AIM-11: parsing costs about 8 times the file in memory; a file over the cap must not reach json.loads
        self.write_padded(4 * 1024 * 1024 + 1)
        with mock.patch.object(store_mod.json, "loads", side_effect=AssertionError("parsed")), \
                self.assertRaises(ValueError):
            self.s.load_sessions()

    def test_at_most_one_byte_past_the_cap_is_read(self):
        # a huge file must not be read into memory either, only enough to know it is over the cap
        asked = []

        class Huge:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n=-1):
                asked.append(n)
                return b" " * (n if n >= 0 else 64 * 1024 * 1024)
        with mock.patch.object(store_mod, "open", lambda *a, **kw: Huge(), create=True), \
                self.assertRaises(ValueError):
            self.s.load_sessions()
        self.assertEqual(asked, [4 * 1024 * 1024 + 1])

    def test_a_long_last_listing_under_the_cap_loads(self):
        # the byte cap replaces the entry cap: 100,000 entries (about 3 MB) are fine
        self.s.save_sessions({"boot": "b", "seen": {}, "listed": [[4_000_000 + i, 9_999_999_999, 4_000_000 + i]
                                                                  for i in range(100_000)]})
        self.assertEqual(len(self.s.load_sessions()["listed"]), 100_000)

    def test_encoded_session_state_is_what_is_written(self):
        data = {"boot": "b", "seen": {"2": [["codex", 2, 1000]]}, "listed": [[2, 1000, 2]]}
        self.s.save_sessions(data)
        self.assertEqual((self.dir / "sessions.json").read_bytes(), store_mod.Store.encode_sessions(data))

    def test_session_state_for_ten_thousand_ids_is_under_one_megabyte(self):
        seen = {str(4_000_000 + i): [["cursor-agent", 4_194_303, 9_999_999_999], ["codex", 4_194_302, 9_999_999_998]]
                for i in range(10_000)}
        self.s.save_sessions({"boot": "5b0c2f1e-aaaa-bbbb-cccc-000000000001", "seen": seen})
        self.assertLess(os.path.getsize(self.dir / "sessions.json"), 1_000_000)


if __name__ == "__main__":
    unittest.main()
