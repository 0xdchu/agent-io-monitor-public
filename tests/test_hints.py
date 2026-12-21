"""Intent O5: hint lines for a rate alert (known agent bugs, build or own writes, yearly volume)."""
import unittest

from agent_io_monitor import hints

MB = 1_000_000
CODEX = "openai/codex#28224"


def lines(agent="codex", files=(), own=500 * MB, kids=500 * MB, rate=3e9, tbw=None):
    return hints.lines(agent, list(files), own, kids, rate, tbw)


class KnownBugTest(unittest.TestCase):
    def test_codex_sqlite_log_and_its_wal_and_shm_name_the_bug_once(self):
        out = lines(files=["/home/u/.codex/logs_2.sqlite", "/home/u/.codex/logs_2.sqlite-wal",
                           "/home/u/.codex/logs_2.sqlite-shm"])
        self.assertEqual(sum(CODEX in x for x in out), 1)

    def test_codex_bug_matches_in_any_agent_session(self):
        out = lines(agent="claude", files=["/root/.codex/logs_1.sqlite-wal"])
        self.assertTrue(any(CODEX in x for x in out))

    def test_codex_bug_needs_the_codex_folder_and_the_log_name(self):
        for f in ("/home/u/logs_2.sqlite", "/home/u/.codex/state.sqlite", "/home/u/x.codex/logs_2.sqlite",
                  "/home/u/.codex/logs_2.sqlite.bak", "/home/u/.codex/sub/logs_2.sqlite"):
            with self.subTest(f=f):
                self.assertFalse(any(CODEX in x for x in lines(files=[f])))

    def test_antigravity_task_log_in_an_agy_or_antigravity_session(self):
        for agent in ("agy", "antigravity"):
            with self.subTest(agent=agent):
                out = lines(agent=agent, files=["/home/u/.gemini/antigravity/x/task-12.log"])
                self.assertTrue(any("Antigravity" in x and "task-" in x for x in out))

    def test_antigravity_task_log_is_not_matched_for_another_agent_or_name(self):
        self.assertFalse(any("Antigravity" in x for x in lines(agent="claude", files=["/w/task-1.log"])))
        self.assertFalse(any("Antigravity" in x for x in lines(agent="agy", files=["/w/task-1.log.gz"])))
        self.assertFalse(any("Antigravity" in x for x in lines(agent="agy", files=["/w/mytask-1.log"])))

    def test_two_known_bugs_and_the_yearly_line_make_three_lines(self):
        out = lines(agent="agy", files=["/h/.codex/logs_2.sqlite", "/h/task-1.log", "/h/task-2.log"])
        self.assertEqual(len(out), 3)
        self.assertTrue(any(CODEX in x for x in out))
        self.assertEqual(sum("Antigravity" in x for x in out), 1)

    def test_a_known_bug_and_the_side_that_wrote_80_percent_both_show(self):
        """AIM-20 O2: the side line is no longer hidden by a known bug."""
        side = {"kids": lines(own=100 * MB, kids=900 * MB)[0], "own": lines(own=900 * MB, kids=100 * MB)[0]}
        for name, own, kids in (("kids", 0, 900 * MB), ("own", 900 * MB, 0)):
            with self.subTest(side=name):
                out = lines(files=["/h/.codex/logs_2.sqlite"], own=own, kids=kids)
                self.assertEqual(len(out), 3)
                self.assertIn(CODEX, out[0])
                self.assertEqual(out[1], side[name])
                self.assertIn("TB/year", out[2])

    def test_a_known_bug_without_an_80_percent_side_has_no_side_line(self):
        out = lines(files=["/h/.codex/logs_2.sqlite"], own=500 * MB, kids=500 * MB)
        self.assertEqual(len(out), 2)

    def test_two_known_bugs_leave_room_only_for_the_yearly_line(self):
        out = lines(agent="agy", files=["/h/.codex/logs_2.sqlite", "/h/task-1.log"], own=0, kids=900 * MB)
        self.assertEqual(len(out), 3)
        self.assertIn(CODEX, out[0])
        self.assertIn("Antigravity", out[1])
        self.assertIn("TB/year", out[2])

    def test_the_codex_line_names_the_fixed_version(self):
        """AIM-20 O7: the claim of a fix names the version the issue's comments give."""
        line = lines(files=["/h/.codex/logs_2.sqlite"])[0]
        self.assertIn("0.145.0 or later", line)
        self.assertIn("closed 07/2026", line)


class ShareTest(unittest.TestCase):
    def test_children_or_self_at_least_80_percent_each_get_their_own_line(self):
        kids = lines(own=200 * MB, kids=800 * MB)
        own = lines(own=800 * MB, kids=200 * MB)
        self.assertEqual((len(kids), len(own)), (2, 2))
        self.assertNotEqual(kids[0], own[0])
        for line in (kids[0], own[0]):
            self.assertNotIn("TB/year", line)
            self.assertNotIn(CODEX, line)
            self.assertNotIn("Antigravity", line)
        self.assertEqual(lines(own=100 * MB, kids=900 * MB)[0], kids[0])
        self.assertEqual(lines(own=900 * MB, kids=100 * MB)[0], own[0])

    def test_neither_side_at_80_percent_gives_only_the_yearly_line(self):
        out = lines(own=790 * MB, kids=210 * MB)
        self.assertEqual(len(out), 1)
        self.assertIn("TB/year", out[0])

    def test_no_bytes_at_all_gives_only_the_yearly_line(self):
        self.assertEqual(len(lines(own=0, kids=0)), 1)


class YearlyTest(unittest.TestCase):
    def test_yearly_volume_at_the_alert_rate_without_tbw(self):
        out = lines(own=1, kids=1, rate=2e9)
        self.assertIn("17.5 TB/year", out[-1])  # 2 GB/h x 8760 h
        self.assertNotIn("%", out[-1])

    def test_share_of_the_rated_endurance_per_year(self):
        out = lines(own=1, kids=1, rate=2e9, tbw=350)
        self.assertIn("17.5 TB/year", out[-1])
        self.assertIn("5.0%", out[-1])
        self.assertIn("350", out[-1])

    def test_the_yearly_line_is_always_last(self):
        out = lines(files=["/h/.codex/logs_2.sqlite"], tbw=600)
        self.assertIn("TB/year", out[-1])

    def test_never_more_than_three_lines(self):
        files = ["/h/.codex/logs_2.sqlite", "/h/task-1.log", "/h/a.log", "/h/node_modules/x"]
        for agent in ("agy", "codex", "claude"):
            for own, kids in ((0, 0), (1, 9), (9, 1), (5, 5)):
                with self.subTest(agent=agent, own=own, kids=kids):
                    self.assertLessEqual(len(lines(agent=agent, files=files, own=own, kids=kids, tbw=600)), 3)


if __name__ == "__main__":
    unittest.main()
