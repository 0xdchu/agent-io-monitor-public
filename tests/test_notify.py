import os
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from agent_io_monitor import notify
from agent_io_monitor.rules import Alert
from tests.helpers import temp_dir

REPO = Path(__file__).resolve().parent.parent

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


class DriveLineTest(unittest.TestCase):
    """AIM-28 O4: the rate and daily alerts end with the drive's SMART line when there is one."""
    LINE = "Drive (SMART): 3.8 TB written so far, 0% of its rated life used, spare 100%."

    def test_rate_alert_carries_the_line_before_the_report_hint(self):
        a = Alert(rule="rate", key=("agy", 1, 1), bytes=600 * MB, rate_bph=2.4e9, self_bytes=1, children_bytes=0)
        lines = notify.format_rate(a, cwd="/w", files=[], env={}, drive=self.LINE).splitlines()
        self.assertEqual(lines[-2:], [self.LINE, "More: python3 -m agent_io_monitor report"])

    def test_daily_alert_ends_with_the_line(self):
        a = Alert(rule="daily", key=None, bytes=51_000 * MB, rate_bph=0, self_bytes=0, children_bytes=0)
        text = notify.format_daily(a, day="2026-12-15", top=[("omlx-server", 51_000 * MB)], drive=self.LINE)
        self.assertEqual(text.splitlines()[-1], self.LINE)

    def test_no_line_leaves_the_text_as_it_was(self):
        a = Alert(rule="rate", key=("agy", 1, 1), bytes=600 * MB, rate_bph=2.4e9, self_bytes=1, children_bytes=0)
        self.assertEqual(notify.format_rate(a, cwd="/w", files=[], env={}, drive=None),
                         notify.format_rate(a, cwd="/w", files=[], env={}))
        d = Alert(rule="daily", key=None, bytes=1, rate_bph=0, self_bytes=0, children_bytes=0)
        self.assertEqual(notify.format_daily(d, day="x", top=[], drive=None), notify.format_daily(d, day="x", top=[]))


class SendTest(unittest.TestCase):
    def test_send_passes_text_on_stdin(self):
        seen = {}

        def run(cmd, **kw):
            seen["cmd"], seen["input"] = cmd, kw.get("input")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        ok, err = notify.send("naïve über ✓", sender="/bin/sender", run=run)
        self.assertEqual((ok, err), (True, None))
        self.assertEqual(seen["cmd"], ["/bin/sender", "-"])
        self.assertEqual(seen["input"], "naïve über ✓")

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



class ResolveSenderTest(unittest.TestCase):
    """Intent O2: AIM_SEND, then the owner's cos-tg-send, then the bundled desktop sender, else none."""

    def setUp(self):
        self.home = temp_dir(self)

    def _cos(self):
        b = self.home / ".local" / "bin"
        b.mkdir(parents=True)
        f = b / "cos-tg-send"
        f.write_text("#!/bin/sh\n")
        f.chmod(0o755)
        return str(f)

    def test_aim_send_wins_over_everything(self):
        self._cos()
        path, _ = notify.resolve_sender(env={"AIM_SEND": "/opt/my-sender"}, home=self.home,
                                        which=lambda n: "/usr/bin/notify-send")
        self.assertEqual(path, "/opt/my-sender")

    def test_empty_aim_send_counts_as_unset(self):
        path, _ = notify.resolve_sender(env={"AIM_SEND": ""}, home=self.home, which=lambda n: None)
        self.assertIsNone(path)

    def test_owners_cos_tg_send_comes_before_the_desktop_sender(self):
        cos = self._cos()
        path, _ = notify.resolve_sender(env={}, home=self.home, which=lambda n: "/usr/bin/notify-send")
        self.assertEqual(path, cos)

    def test_bundled_desktop_sender_when_notify_send_is_on_the_path(self):
        asked = []

        def which(name):
            asked.append(name)
            return "/usr/bin/notify-send" if name == "notify-send" else None
        path, _ = notify.resolve_sender(env={}, home=self.home, which=which)
        self.assertIn("notify-send", asked)
        self.assertEqual(Path(path), REPO / "senders" / "aim-desktop-send")
        self.assertTrue(os.access(path, os.X_OK))

    def test_an_unsearchable_local_folder_counts_as_no_cos_tg_send(self):
        local = self.home / ".local"
        local.mkdir()
        local.chmod(0)
        self.addCleanup(local.chmod, 0o755)
        if os.access(local, os.X_OK):
            self.skipTest("permissions are not enforced for this user")
        path, _ = notify.resolve_sender(env={}, home=self.home, which=lambda n: None)
        self.assertIsNone(path)
        # An empty PATH hides notify-send: resolve_sender's default `which` is bound when the module loads,
        # so patching notify.shutil.which would not reach it (and on a desktop with notify-send the test
        # would run the real desktop sender).
        with mock.patch.dict(os.environ, {"HOME": str(self.home), "PATH": ""}):
            os.environ.pop("AIM_SEND", None)
            ok, err = notify.send("x")
        self.assertFalse(ok)
        self.assertIn("AIM_SEND", err)

    def test_no_sender_at_all(self):
        path, reason = notify.resolve_sender(env={}, home=self.home, which=lambda n: None)
        self.assertIsNone(path)
        self.assertTrue(reason)

    def test_defaults_read_the_environment_and_the_home_folder(self):
        cos = self._cos()
        with mock.patch.dict(os.environ, {"HOME": str(self.home), "AIM_SEND": "/opt/from-env"}):
            self.assertEqual(notify.resolve_sender()[0], "/opt/from-env")
            del os.environ["AIM_SEND"]
            self.assertEqual(notify.resolve_sender()[0], cos)

    def test_unpatched_send_runs_the_sender_named_by_aim_send(self):
        got = self.home / "got.txt"
        script = self.home / "sender"
        script.write_text(f"#!/bin/sh\n[ \"$1\" = - ] || exit 2\ncat > '{got}'\n")
        script.chmod(0o755)
        with mock.patch.dict(os.environ, {"AIM_SEND": str(script)}):
            ok, err = notify.send("naïve über ✓")
        self.assertEqual((ok, err), (True, None))
        self.assertEqual(got.read_text(), "naïve über ✓")

    def test_send_without_any_sender_names_aim_send_and_runs_nothing(self):
        ran = []
        with mock.patch.object(notify, "resolve_sender", return_value=(None, "no sender")):
            ok, err = notify.send("x", run=lambda *a, **k: ran.append(a))
        self.assertFalse(ok)
        self.assertIn("AIM_SEND", err)
        self.assertIn("README", err)
        self.assertEqual(ran, [])

    def test_send_uses_the_resolved_sender(self):
        seen = []

        def run(cmd, **kw):
            seen.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        with mock.patch.object(notify, "resolve_sender", return_value=("/x/aim-desktop-send", "desktop")):
            ok, _ = notify.send("x", run=run)
        self.assertTrue(ok)
        self.assertEqual(seen, [["/x/aim-desktop-send", "-"]])


class HintLinesInAlertTest(unittest.TestCase):
    """Intent O5: the rate alert carries the hint lines and the yearly line; AIM_SSD_TBW adds the share."""

    def _alert(self, agent="codex", rate=3e9, own=600 * MB, kids=150 * MB):
        return Alert(rule="rate", key=(agent, 77, 1), bytes=own + kids, rate_bph=rate, self_bytes=own,
                     children_bytes=kids)

    def test_known_codex_bug_and_yearly_share(self):
        text = notify.format_rate(self._alert(), cwd="/w", files=["/home/u/.codex/logs_2.sqlite-wal"],
                                  env={"AIM_SSD_TBW": "600"})
        self.assertIn("openai/codex#28224", text)
        self.assertIn("26.3 TB/year", text)
        self.assertIn("4.4%", text)

    def test_hint_lines_come_after_the_file_list(self):
        text = notify.format_rate(self._alert(), cwd="/w", files=["/home/u/.codex/logs_2.sqlite"], env={})
        self.assertLess(text.index("/home/u/.codex/logs_2.sqlite"), text.index("openai/codex#28224"))

    def test_hint_looks_past_the_files_the_alert_lists(self):
        files = [f"/f{i}" for i in range(10)] + ["/home/u/.codex/logs_2.sqlite"]
        text = notify.format_rate(self._alert(), cwd="/w", files=files, env={})
        self.assertIn("openai/codex#28224", text)

    def test_without_tbw_only_the_yearly_volume(self):
        text = notify.format_rate(self._alert(), cwd="/w", files=[], env={})
        self.assertIn("26.3 TB/year", text)
        self.assertNotIn("%", text)

    def test_a_tbw_that_is_not_a_positive_number_is_ignored(self):
        for bad in ("abc", "0", "-5", "", "nan", "inf"):
            with self.subTest(bad=bad):
                text = notify.format_rate(self._alert(), cwd="/w", files=[], env={"AIM_SSD_TBW": bad})
                self.assertIn("26.3 TB/year", text)
                self.assertNotIn("%", text)

    def test_tbw_is_read_from_the_environment_by_default(self):
        with mock.patch.dict(os.environ, {"AIM_SSD_TBW": "600"}):
            text = notify.format_rate(self._alert(), cwd="/w", files=[])
        self.assertIn("4.4%", text)



class ResolveSenderWithoutHomeTest(unittest.TestCase):
    """AIM-21 O7: no home folder counts as no cos-tg-send; the rest of the order holds."""

    def _no_home(self):
        return mock.patch.object(Path, "home", side_effect=RuntimeError("Could not determine home directory."))

    def test_no_home_falls_through_to_the_desktop_sender_or_none(self):
        with self._no_home():
            path, why = notify.resolve_sender(env={}, which=lambda n: "/usr/bin/notify-send")
            self.assertTrue(path.endswith("aim-desktop-send"), path)
            path, why = notify.resolve_sender(env={}, which=lambda n: None)
            self.assertIsNone(path)
            self.assertEqual(notify.resolve_sender(env={"AIM_SEND": "/opt/s"})[0], "/opt/s")

    def test_send_without_a_home_folder_says_no_sender(self):
        with self._no_home(), mock.patch.dict(os.environ, {"PATH": ""}):
            os.environ.pop("AIM_SEND", None)
            ok, err = notify.send("x")
        self.assertFalse(ok)
        self.assertIn("AIM_SEND", err)


if __name__ == "__main__":
    unittest.main()
