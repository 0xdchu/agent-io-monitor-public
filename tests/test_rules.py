import unittest

from agent_io_monitor.attribution import Delta
from agent_io_monitor.rules import Evaluator

MB = 1_000_000
KEY = ("codex", 300, 3000)


def day(t):
    return "2026-12-15" if t < 86_400 else "2026-12-16"


class RateRuleTest(unittest.TestCase):
    def setUp(self):
        self.e = Evaluator(day_fn=day)

    def feed_minutes(self, n, per_minute, start=0):
        fired = []
        for i in range(n):
            t0, t1 = start + i * 60, start + (i + 1) * 60
            for a in self.e.feed(t0, t1, {KEY: Delta(per_minute, 0)}):
                fired.append((t1, a))
        return fired

    def test_fires_once_window_is_full_and_rate_reached(self):
        fired = self.feed_minutes(15, 34 * MB)  # 510 MB in 15 min = 2.04 GB/h
        self.assertEqual(len(fired), 1)
        t, a = fired[0]
        self.assertEqual(t, 900)
        self.assertEqual(a.rule, "rate")
        self.assertEqual(a.key, KEY)
        self.assertAlmostEqual(a.rate_bph, 2.04e9, delta=1e7)

    def test_no_fire_before_window_is_full_even_on_a_burst(self):
        fired = self.feed_minutes(14, 600 * MB)
        self.assertEqual(fired, [])

    def test_below_threshold_never_fires(self):
        self.assertEqual(self.feed_minutes(60, 33 * MB), [])  # 1.98 GB/h

    def test_unsent_alert_retries_next_sample(self):
        fired = self.feed_minutes(17, 40 * MB)
        self.assertEqual([t for t, _ in fired], [900, 960, 1020])

    def test_sent_alert_repeats_after_six_hours_only(self):
        sent_at = []
        for i in range(400):
            t0, t1 = i * 60, (i + 1) * 60
            for a in self.e.feed(t0, t1, {KEY: Delta(40 * MB, 0)}):
                self.e.mark_sent(a, t1)
                sent_at.append(t1)
        self.assertEqual(sent_at, [900, 900 + 6 * 3600])

    def test_alert_reports_self_and_children_split(self):
        out = []
        for i in range(15):
            out += self.e.feed(i * 60, (i + 1) * 60, {KEY: Delta(10 * MB, 30 * MB)})
        self.assertEqual(out[0].self_bytes, 150 * MB)
        self.assertEqual(out[0].children_bytes, 450 * MB)

    def test_timer_jitter_does_not_inflate_the_rate(self):
        # samples 61 s apart: 16 of them fall in the last 15 minutes; a steady 1.9 GB/h must not fire
        per = int(1.9e9 * 61 / 3600)
        out = []
        for i in range(40):
            out += self.e.feed(i * 61, (i + 1) * 61, {KEY: Delta(per, 0)})
        self.assertEqual(out, [])

    def test_rate_divides_by_the_real_span(self):
        # samples 61 s apart: a steady 1.97 GB/h spans 915 s; dividing by a nominal 900 s would read 2.003
        per = int(1.97e9 * 61 / 3600)
        out = []
        for i in range(40):
            out += self.e.feed(i * 61, (i + 1) * 61, {KEY: Delta(per, 0)})
        self.assertEqual(out, [])

    def test_wall_clock_step_back_does_not_delay_the_alert(self):
        fired = []
        for i in range(15):
            wall = 100_000 + i * 60 - (3600 if i >= 10 else 0)  # clock set back one hour at minute 10
            for a in self.e.feed(wall, wall + 60, {KEY: Delta(40 * MB, 0)}, m0=i * 60, m1=(i + 1) * 60):
                fired.append(i + 1)
        self.assertEqual(fired, [15])

    def test_wall_clock_step_forward_does_not_bring_the_alert_forward(self):
        fired = []
        for i in range(15):
            wall = 100_000 + i * 60 + (3600 if i >= 3 else 0)  # clock set forward one hour at minute 3
            for a in self.e.feed(wall, wall + 60, {KEY: Delta(700 * MB, 0)}, m0=i * 60, m1=(i + 1) * 60):
                fired.append(i + 1)
        self.assertEqual(fired[:1], [15])

    def test_restored_last_sent_holds_the_repeat_after_a_restart(self):
        e = Evaluator(day_fn=day, last_sent={KEY: 0.0})
        out = []
        for i in range(30):
            out += e.feed(1000 + i * 60, 1000 + (i + 1) * 60, {KEY: Delta(40 * MB, 0)})
        self.assertEqual([a for a in out if a.rule == "rate"], [])


class DailyRuleTest(unittest.TestCase):
    def test_fires_once_per_day_when_total_passes_limit(self):
        e = Evaluator(day_fn=day, threshold_bph=1e15)
        sent = []
        for i in range(30):
            t0, t1 = i * 3600, (i + 1) * 3600
            for a in e.feed(t0, t1, {KEY: Delta(3_000 * MB, 0)}):  # 3 GB/h, 72 GB/day
                e.mark_sent(a, t1)
                sent.append((a.rule, t1))
        daily = [t for r, t in sent if r == "daily"]
        # 17 h × 3 GB = 51 GB > 50 GB on day one; day two only reaches 21 GB by hour 30
        self.assertEqual(daily, [17 * 3600])

    def test_day_total_survives_restart_through_base(self):
        e = Evaluator(day_fn=day, threshold_bph=1e15, day_base={"2026-12-15": 49_900 * MB})
        out = e.feed(0, 60, {KEY: Delta(200 * MB, 0)})
        self.assertEqual([a.rule for a in out], ["daily"])

    def test_new_day_resets_total(self):
        e = Evaluator(day_fn=day, threshold_bph=1e15, day_base={"2026-12-15": 49_900 * MB})
        out = e.feed(86_400, 86_460, {KEY: Delta(200 * MB, 0)})
        self.assertEqual(out, [])

    def test_restored_daily_sent_day_does_not_send_again(self):
        e = Evaluator(day_fn=day, threshold_bph=1e15, day_base={"2026-12-15": 60_000 * MB},
                      daily_sent_for="2026-12-15")
        self.assertEqual(e.feed(0, 60, {KEY: Delta(1, 0)}), [])


if __name__ == "__main__":
    unittest.main()
