import subprocess
import unittest

from agent_io_monitor import notify
from agent_io_monitor.rules import Alert

MB = 1_000_000


class FormatTest(unittest.TestCase):
    def test_rate_message_names_agent_pid_folder_rate_split_and_files(self):
        a = Alert(rule="rate", key=("agy", 4242, 1), bytes=600 * MB, rate_bph=2.4e9,
                  self_bytes=500 * MB, children_bytes=100 * MB)
        text = notify.format_rate(a, cwd="/home/u/repo", files=["/home/u/.gemini/task-1.log"])
        for part in ("agy", "4242", "/home/u/repo", "2.4 GB/h", "500 MB", "100 MB", "/home/u/.gemini/task-1.log"):
            self.assertIn(part, text)

    def test_rate_message_caps_file_list(self):
        a = Alert(rule="rate", key=("codex", 1, 1), bytes=1, rate_bph=3e9, self_bytes=1, children_bytes=0)
        text = notify.format_rate(a, cwd="/w", files=[f"/f{i}" for i in range(20)])
        self.assertIn("/f4", text)
        self.assertNotIn("/f5", text)

    def test_daily_message(self):
        a = Alert(rule="daily", key=None, bytes=51_000 * MB, rate_bph=0, self_bytes=0, children_bytes=0)
        text = notify.format_daily(a, day="2026-12-15", top=[("codex", 40_000 * MB), ("claude", 11_000 * MB)])
        for part in ("51.0 GB", "2026-12-15", "codex", "40.0 GB"):
            self.assertIn(part, text)


class SendTest(unittest.TestCase):
    def test_send_passes_text_on_stdin(self):
        seen = {}

        def run(cmd, **kw):
            seen["cmd"], seen["input"] = cmd, kw.get("input")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        ok, err = notify.send("xin chào", sender="/bin/sender", run=run)
        self.assertEqual((ok, err), (True, None))
        self.assertEqual(seen["cmd"], ["/bin/sender", "-"])
        self.assertEqual(seen["input"], "xin chào")

    def test_send_failure_is_reported_not_raised(self):
        def run(cmd, **kw):
            return subprocess.CompletedProcess(cmd, 1, "", "telegram error: 429")

        ok, err = notify.send("x", sender="/bin/sender", run=run)
        self.assertFalse(ok)
        self.assertIn("429", err)

    def test_unencodable_text_is_reported_not_raised(self):
        ok, err = notify.send("/home/u/r\udcffepo", sender="/bin/cat")
        self.assertFalse(ok)
        self.assertTrue(err)

    def test_missing_sender_is_reported_not_raised(self):
        ok, err = notify.send("x", sender="/nonexistent/cos-tg-send")
        self.assertFalse(ok)
        self.assertTrue(err)


if __name__ == "__main__":
    unittest.main()
