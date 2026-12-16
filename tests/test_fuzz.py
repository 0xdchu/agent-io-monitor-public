"""AIM-6: the fuzz model of session attribution credits no process-sample to the wrong agent. Its run time (about
1 s) is measured in each plan's Proof, not asserted here: a busy machine would fail a correct run (AIM-8)."""
import unittest

from tests import fuzz_model

PROBES = (15670, 46636)  # AIM-6: an agent that exec'd and left its id between two samples
RESTART_PROBES = (1338, 1365)  # AIM-11: restart seeds where a restore that forgets the history gives a wrong credit
TAKEOVER_PROBES = (2790, 12462)  # AIM-11: an agent that took over before the restart is credited after it (accepted)


class FuzzTest(unittest.TestCase):
    def test_no_wrong_credit_on_the_fixed_seeds(self):
        wrong, _, owned, bad = fuzz_model.totals([*range(300), *PROBES, *RESTART_PROBES, *TAKEOVER_PROBES])
        self.assertGreater(owned, 0)
        self.assertEqual(wrong, 0, f"wrong credits in seeds {bad[:5]}")

    def test_a_third_of_the_seeds_restart(self):
        self.assertEqual(sum(fuzz_model.restart_at(s) is not None for s in range(300)), 100)
        self.assertTrue(all(1 <= fuzz_model.restart_at(s) < 25 for s in range(0, 300, 3)))

    def test_a_restart_seed_runs_a_restored_tracker(self):
        from agent_io_monitor.attribution import Tracker
        restored = []

        class Counting(Tracker):
            def restore(self, seen, listed=None):
                restored.append(listed is not None)
                super().restore(seen, listed)
        fuzz_model.totals(range(30), tracker_cls=Counting)
        self.assertEqual(restored, [True] * 10)

    def test_the_model_finds_a_restart_that_forgets_the_history(self):
        # the accepted limit at a restart must stay narrow enough to see a restore that drops what each id held
        from agent_io_monitor.attribution import Tracker

        class NoHistory(Tracker):
            def restore(self, seen, listed=None):
                super().restore({}, listed)
        wrong, _, _, _ = fuzz_model.totals(RESTART_PROBES, tracker_cls=NoHistory)
        self.assertGreater(wrong, 0)

    def test_the_model_finds_a_wrong_credit(self):
        # a Tracker that puts every process in the first agent session it sees must be caught
        from agent_io_monitor.attribution import Tracker

        class Greedy(Tracker):
            def update(self, snap, *a, **kw):
                out = super().update(snap, *a, **kw)
                first = next(iter(sorted(set(self.members.values()))), None)
                if first is not None:
                    for k in snap:
                        self.members.setdefault(k, first)
                return out
        wrong, _, _, _ = fuzz_model.totals(range(20), tracker_cls=Greedy)
        self.assertGreater(wrong, 0)


if __name__ == "__main__":
    unittest.main()
