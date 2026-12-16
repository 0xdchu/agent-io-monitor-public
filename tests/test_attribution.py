import unittest

from agent_io_monitor.attribution import Tracker
from tests.helpers import proc, snap

MB = 1_000_000


def total(deltas, key):
    d = deltas[key]
    return d.self_bytes + d.children_bytes


def group(p, pgid, sid):
    return p.__class__(**{**p.__dict__, "pgid": pgid, "sid": sid})


def claude(write=0, **kw):
    return proc(100, 1, write, comm="claude", agent=True, **kw)


class AttributionTest(unittest.TestCase):
    def setUp(self):
        self.t = Tracker()
        self.claude = ("claude", 100, 1000)

    def test_first_snapshot_is_baseline(self):
        self.assertEqual(self.t.update(snap(claude(5 * MB))), {})

    def test_process_present_at_start_is_baseline_not_burst(self):
        self.t.update(snap(claude(12_000 * MB), proc(200, 100, 900 * MB)))
        out = self.t.update(snap(claude(12_001 * MB), proc(200, 100, 902 * MB)))
        self.assertEqual(total(out, self.claude), 3 * MB)

    def test_root_and_child_split_self_and_children(self):
        self.t.update(snap(claude(4 * MB), proc(200, 100, 1 * MB)))
        out = self.t.update(snap(claude(6 * MB), proc(200, 100, 5 * MB)))
        d = out[self.claude]
        self.assertEqual((d.self_bytes, d.children_bytes), (2 * MB, 4 * MB))

    def test_child_started_between_samples_counts_in_full(self):
        self.t.update(snap(claude()))
        out = self.t.update(snap(claude(), proc(300, 100, 7 * MB)))
        self.assertEqual(out[self.claude].children_bytes, 7 * MB)

    def test_grandchild_joins_through_its_parent(self):
        self.t.update(snap(claude()))
        out = self.t.update(snap(claude(), proc(300, 100, 1 * MB), proc(301, 300, 2 * MB)))
        self.assertEqual(total(out, self.claude), 3 * MB)

    def test_reaped_child_is_never_counted_again(self):
        # a dead child's lifetime bytes appear in its parent's process counter, never in a thread counter
        self.t.update(snap(claude(10 * MB), proc(200, 100, 50 * MB)))
        out = self.t.update(snap(claude(10 * MB)))
        self.assertEqual(total(out, self.claude), 0)
        out = self.t.update(snap(claude(11 * MB)))
        self.assertEqual(total(out, self.claude), 1 * MB)

    def test_nested_agent_is_its_own_session_and_its_exit_adds_nothing_to_the_outer(self):
        codex = ("codex", 300, 3000)
        self.t.update(snap(claude(), proc(200, 100), proc(300, 200, comm="codex", agent=True)))
        out = self.t.update(snap(claude(), proc(200, 100), proc(300, 200, 800 * MB, comm="codex", agent=True)))
        self.assertEqual((total(out, codex), total(out, self.claude)), (800 * MB, 0))
        out = self.t.update(snap(claude(), proc(200, 100)))
        self.assertEqual(total(out, self.claude), 0)
        self.assertNotIn(codex, out)

    def test_member_that_execs_into_an_agent_opens_a_new_session(self):
        self.t.update(snap(claude(), proc(300, 100)))
        out = self.t.update(snap(claude(), proc(300, 100, 2 * MB, comm="gemini", agent=True)))
        self.assertEqual(total(out, ("gemini", 300, 3000)), 2 * MB)
        self.assertEqual(total(out, self.claude), 0)

    def test_detached_process_stays_in_its_session(self):
        self.t.update(snap(claude(), proc(200, 100)))
        out = self.t.update(snap(claude(), proc(200, 1, 9 * MB)))
        self.assertEqual(total(out, self.claude), 9 * MB)

    def test_detached_process_keeps_session_alive_after_root_exits(self):
        self.t.update(snap(claude(), proc(200, 100)))
        self.t.update(snap(proc(200, 1, 1 * MB)))
        out = self.t.update(snap(proc(200, 1, 4 * MB)))
        self.assertEqual(total(out, self.claude), 3 * MB)

    def test_pid_reuse_is_a_new_process(self):
        self.t.update(snap(claude(), proc(200, 100, 90 * MB, start=5000)))
        out = self.t.update(snap(claude(), proc(200, 100, 1 * MB, start=6000)))
        self.assertEqual(total(out, self.claude), 1 * MB)

    def test_non_agent_processes_outside_sessions_are_ignored(self):
        self.t.update(snap(proc(50, 1, 0, comm="qemu")))
        self.assertEqual(self.t.update(snap(proc(50, 1, 900 * MB, comm="qemu"))), {})

    def test_thread_exit_and_new_thread(self):
        # thread 101 wrote 300 MB and exited; thread 102 is new
        self.t.update(snap(claude(threads=[(100, 0), (101, 300 * MB)])))
        out = self.t.update(snap(claude(threads=[(100, 5 * MB), (102, 15 * MB)])))
        self.assertEqual((out[self.claude].self_bytes, out[self.claude].children_bytes), (20 * MB, 0))

    def test_dead_main_thread_keeps_counting_live_threads(self):
        self.t.update(snap(claude(threads=[(100, 10 * MB), (101, 40 * MB)])))
        out = self.t.update(snap(claude(threads=[(101, 48 * MB)])))
        self.assertEqual(total(out, self.claude), 8 * MB)

    def test_hidden_process_counts_nothing_and_adds_nothing_later(self):
        # zombie, setuid exec or another user's process: no readable thread
        self.t.update(snap(claude(), proc(200, 100, 8 * MB)))
        out = self.t.update(snap(claude(), proc(200, 100, threads=[(200, None)])))
        self.assertEqual(total(out, self.claude), 0)
        out = self.t.update(snap(claude()))
        self.assertEqual(total(out, self.claude), 0)

    def test_hidden_then_readable_counts_only_growth_since_last_seen(self):
        self.t.update(snap(claude(), proc(200, 100, 8 * MB)))
        for _ in range(3):
            self.t.update(snap(claude(), proc(200, 100, threads=[(200, None)])))
        out = self.t.update(snap(claude(), proc(200, 100, 11 * MB)))
        self.assertEqual(total(out, self.claude), 3 * MB)

    def test_thread_hidden_at_first_sight_sets_a_baseline_when_it_shows(self):
        # a non-dumpable process that execs a normal program: its old bytes must not arrive as a burst
        self.t.update(snap(claude(), proc(200, 100, threads=[(200, None)])))
        self.t.update(snap(claude(), proc(200, 100, threads=[(200, None)])))
        out = self.t.update(snap(claude(), proc(200, 100, 400 * MB)))
        self.assertEqual(total(out, self.claude), 0)
        out = self.t.update(snap(claude(), proc(200, 100, 404 * MB)))
        self.assertEqual(total(out, self.claude), 4 * MB)

    def test_exec_from_a_non_main_thread_is_not_counted_twice(self):
        # thread 201 wrote 4 MB (counted), then exec'd: the kernel gives it tid 200 with its own counter
        self.t.update(snap(claude(), proc(200, 100, threads=[(200, 0), (201, 0)], cwd="/a")))
        p1 = proc(200, 100, threads=[(200, 0), (201, 4 * MB)])
        p1 = p1.__class__(**{**p1.__dict__, "image": (1, 111)})
        out = self.t.update(snap(claude(), p1))
        self.assertEqual(total(out, self.claude), 4 * MB)
        p2 = proc(200, 100, threads=[(200, 4 * MB)])
        p2 = p2.__class__(**{**p2.__dict__, "image": (1, 222)})
        out = self.t.update(snap(claude(), p2))
        self.assertEqual(total(out, self.claude), 0)
        p3 = p2.__class__(**{**p2.__dict__, "threads": ((200, 5 * MB),)})
        out = self.t.update(snap(claude(), p3))
        self.assertEqual(total(out, self.claude), 1 * MB)

    def test_background_job_whose_shell_exited_joins_through_its_session(self):
        # the agent's tool shell 200 leads session 200 and ran `cmd &`; the shell exits before the next
        # sample, so the job 300 is first seen with parent 1 but still in session 200
        self.t.update(snap(claude(), group(proc(200, 100), 200, 200)))
        out = self.t.update(snap(claude(), group(proc(300, 1, 6 * MB), 200, 200)))
        self.assertEqual(out[self.claude].children_bytes, 6 * MB)

    def test_unrelated_process_in_a_foreign_session_does_not_join(self):
        self.t.update(snap(claude(), group(proc(50, 1), 50, 50)))
        out = self.t.update(snap(claude(), group(proc(60, 1, 9 * MB), 50, 50)))
        self.assertEqual(total(out, self.claude), 0)

    def test_pipeline_partner_in_an_agent_led_group_does_not_join(self):
        # `claude -p ... | tee out.log` from a job-control shell 10 (session 10): tee shares claude's group
        c = group(proc(100, 10, comm="claude", agent=True), 100, 10)
        self.t.update(snap(group(proc(10, 1), 10, 10), c, group(proc(101, 10), 100, 10)))
        out = self.t.update(snap(group(proc(10, 1), 10, 10), c, group(proc(101, 10, 5 * MB), 100, 10)))
        self.assertEqual(total(out, self.claude), 0)

    def test_orphan_in_a_session_shared_by_two_agent_sessions_joins_neither(self):
        # claude -> bash 200 (leads session 200) -> codex 300; an orphan 400 of codex is in session 200
        procs = [claude(), group(proc(200, 100), 200, 200), group(proc(300, 200, comm="codex", agent=True), 300, 200)]
        self.t.update(snap(*procs))
        out = self.t.update(snap(*procs, group(proc(400, 1, 7 * MB), 400, 200)))
        self.assertEqual((total(out, self.claude), total(out, ("codex", 300, 3000))), (0, 0))

    def test_hidden_process_with_masked_addresses_is_not_taken_for_an_exec(self):
        p1 = proc(200, 100, 8 * MB)
        p1 = p1.__class__(**{**p1.__dict__, "image": (4096, 777)})
        self.t.update(snap(claude(), p1))
        p2 = p1.__class__(**{**p1.__dict__, "image": (), "threads": ((200, None),)})
        self.t.update(snap(claude(), p2))
        p3 = p1.__class__(**{**p1.__dict__, "threads": ((200, 10 * MB),)})
        out = self.t.update(snap(claude(), p3))
        self.assertEqual(total(out, self.claude), 2 * MB)

    def test_counter_going_backwards_is_zero_not_negative(self):
        self.t.update(snap(claude(10 * MB)))
        out = self.t.update(snap(claude(2 * MB)))
        self.assertEqual(total(out, self.claude), 0)

    def test_session_info_exposes_root(self):
        self.t.update(snap(claude(cwd="/repo"), proc(200, 100)))
        info = self.t.session_info(self.claude)
        self.assertEqual((info.cwd, info.member_pids), ("/repo", [100, 200]))

    def test_exec_into_a_program_hidden_for_a_while_is_still_noticed(self):
        a = proc(200, 100, threads=[(200, 0), (201, 0)])
        a = a.__class__(**{**a.__dict__, "image": (1, 111)})
        self.t.update(snap(claude(), a))
        out = self.t.update(snap(claude(), a.__class__(**{**a.__dict__, "threads": ((200, 0), (201, 4 * MB))})))
        self.assertEqual(total(out, self.claude), 4 * MB)
        # thread 201 execs into a non-dumpable program: counters and addresses are masked for a while
        hidden = a.__class__(**{**a.__dict__, "threads": ((200, None),), "image": ()})
        self.t.update(snap(claude(), hidden))
        self.t.update(snap(claude(), hidden))
        shown = a.__class__(**{**a.__dict__, "threads": ((200, 4 * MB),), "image": (1, 222)})
        out = self.t.update(snap(claude(), shown))
        self.assertEqual(total(out, self.claude), 0)

    def test_orphan_of_a_nested_agent_stays_out_after_the_nested_agent_exits(self):
        # claude -> bash 200 (leads session 200) -> codex 300; orphan 400 of codex in session 200; codex exits
        base = [claude(), group(proc(200, 100), 200, 200)]
        codex = group(proc(300, 200, comm="codex", agent=True), 300, 200)
        self.t.update(snap(*base, codex))
        self.t.update(snap(*base, codex, group(proc(400, 1, 7 * MB), 400, 200)))
        out = self.t.update(snap(*base, group(proc(400, 1, 9 * MB), 400, 200)))
        self.assertEqual(total(out, self.claude), 0)
        out = self.t.update(snap(*base, group(proc(400, 1, 30 * MB), 400, 200)))
        self.assertEqual(total(out, self.claude), 0)
        self.assertNotIn(400, self.t.session_info(self.claude).member_pids)

    def test_orphan_stays_out_when_the_shell_exited_before_both_sessions_were_seen_together(self):
        # claude -> shell 200 (leads session 200); the shell starts codex 300 in the background and exits
        # before the next sample; codex's orphan 400 stays in session 200 after codex exits
        self.t.update(snap(claude(), group(proc(200, 100), 200, 200)))
        self.t.update(snap(claude(), group(proc(300, 1, comm="codex", agent=True), 300, 200),
                           group(proc(400, 1, 1 * MB), 400, 200)))
        out = self.t.update(snap(claude(), group(proc(400, 1, 5 * MB), 400, 200)))
        self.assertEqual(total(out, self.claude), 0)
        out = self.t.update(snap(claude(), group(proc(400, 1, 4980 * MB), 400, 200)))
        self.assertEqual(total(out, self.claude), 0)

    def test_shell_nested_agent_and_orphan_all_first_seen_together_join_neither(self):
        shell = group(proc(200, 100), 200, 200)
        self.t.update(snap(claude(), shell, group(proc(300, 200, comm="codex", agent=True), 300, 200),
                           group(proc(400, 1, 1 * MB), 400, 200)))
        out = self.t.update(snap(claude(), shell, group(proc(400, 1, 9 * MB), 400, 200)))
        self.assertEqual(total(out, self.claude), 0)

    def test_nested_agent_that_changes_its_own_session_after_forking_leaves_its_orphan_out(self):
        # claude leads session 100; codex forks 400 in session 100, then calls setsid() itself; 400's child
        # 500 is orphaned in session 100; all first seen in one sample
        lead = group(claude(), 100, 100)
        self.t.update(snap(lead))
        self.t.update(snap(lead, group(proc(300, 100, comm="codex", agent=True), 300, 300),
                           group(proc(400, 300), 400, 100), group(proc(500, 1, 1 * MB), 500, 100)))
        out = self.t.update(snap(lead, group(proc(300, 100, comm="codex", agent=True), 300, 300),
                                 group(proc(400, 300), 400, 100), group(proc(500, 1, 3999 * MB), 500, 100)))
        self.assertEqual(total(out, self.claude), 0)

    def test_membership_does_not_depend_on_the_order_processes_are_listed(self):
        # shell 50 leads session 50 and is listed before its parent 60, with the same start tick; codex 300
        # runs in session 50 with an orphan 400; codex exits before the next sample
        a = proc(60, 100, start=2000)
        b = group(proc(50, 60, start=2000), 50, 50)
        codex = group(proc(300, 50, comm="codex", agent=True), 300, 50)
        self.t.update({(b.pid, b.start): b, (a.pid, a.start): a, (100, 1000): claude(),
                       (300, 3000): codex, (400, 4000): group(proc(400, 1, 1 * MB), 400, 50)})
        self.assertIn(50, self.t.session_info(self.claude).member_pids)
        out = self.t.update(snap(b, a, claude(), group(proc(400, 1, 899 * MB), 400, 50)))
        self.assertEqual(total(out, self.claude), 0)

    def test_orphan_of_a_shell_that_exec_ed_into_an_agent_joins_nobody(self):
        # claude's shell 200 leads session 200, then execs into codex (bash -c 'codex ...'); orphan 400
        self.t.update(snap(claude(), group(proc(200, 100), 200, 200)))
        codex = group(proc(200, 100, comm="codex", agent=True), 200, 200)
        self.t.update(snap(claude(), codex, group(proc(400, 1, 1 * MB), 400, 200)))
        out = self.t.update(snap(claude(), codex, group(proc(400, 1, 9 * MB), 400, 200)))
        self.assertEqual((total(out, self.claude), total(out, ("codex", 200, 2000))), (0, 0))

    def test_background_job_that_joined_through_its_session_brings_its_detached_child(self):
        # the shell 200 ran `nohup job &` and exited; job 300 started worker 310 in a new session (setsid)
        self.t.update(snap(claude(), group(proc(200, 100), 200, 200)))
        self.t.update(snap(claude(), group(proc(300, 1), 300, 200), group(proc(310, 300), 310, 310)))
        self.assertIn(310, self.t.session_info(self.claude).member_pids)  # in the sample the job joined
        out = self.t.update(snap(claude(), group(proc(300, 1), 300, 200), group(proc(310, 300, 5 * MB), 310, 310)))
        self.assertEqual(out[self.claude].children_bytes, 5 * MB)

    def test_session_led_by_a_member_that_joined_through_its_session_keeps_its_orphans(self):
        # job 300 joins through session 200; its worker 310 leads session 310 and has a background child
        # 320 there; the worker exits before the next sample, 320 stays in session 310
        self.t.update(snap(claude(), group(proc(200, 100), 200, 200)))
        out = self.t.update(snap(claude(), group(proc(300, 1), 300, 200), group(proc(310, 300), 310, 310),
                                 group(proc(320, 1, 3000 * MB), 320, 310)))
        self.assertEqual(out[self.claude].children_bytes, 3000 * MB)  # joins in the sample it is first seen
        self.t.update(snap(claude(), group(proc(300, 1), 300, 200), group(proc(320, 1, 3002 * MB), 320, 310)))
        out = self.t.update(snap(claude(), group(proc(300, 1), 300, 200), group(proc(320, 1, 3009 * MB), 320, 310)))
        self.assertEqual(out[self.claude].children_bytes, 7 * MB)

    def test_nested_agent_in_a_session_opened_by_a_job_that_joined_through_its_session(self):
        # the shell 200 ran `nohup job &` and exited; job 300 starts wrapper 310 in a new session (setsid);
        # codex 400 runs in session 310 and its grandchild 500 is orphaned there; codex then exits
        self.t.update(snap(claude(), group(proc(200, 100), 200, 200)))
        job, wrap = group(proc(300, 1), 300, 200), group(proc(310, 300), 310, 310)
        out = self.t.update(snap(claude(), job, wrap, group(proc(400, 310, comm="codex", agent=True), 400, 310),
                                 group(proc(500, 1, 1 * MB), 500, 310)))
        self.assertEqual(out[self.claude].children_bytes, 0)
        out = self.t.update(snap(claude(), job, wrap, group(proc(500, 1, 4000 * MB), 500, 310)))
        self.assertEqual(out[self.claude].children_bytes, 0)
        out = self.t.update(snap(claude(), job, group(proc(500, 1, 8000 * MB), 500, 310)))
        self.assertEqual(out[self.claude].children_bytes, 0)

    def test_process_listed_before_the_job_that_leads_its_session_joins_in_the_same_sample(self):
        # job 300 joins through session 200; its worker 310 leads session 310; 320 in session 310 has the
        # same start tick as the job and is listed first
        self.t.update(snap(claude(), group(proc(200, 100), 200, 200)))
        early = group(proc(320, 1, 50 * MB, start=3000), 320, 310)
        out = self.t.update({(320, 3000): early, (100, 1000): claude(), (300, 3000): group(proc(300, 1), 300, 200),
                             (310, 3100): group(proc(310, 300, start=3100), 310, 310)})
        self.assertEqual(out[self.claude].children_bytes, 50 * MB)

    def test_a_mixed_session_id_is_forgotten_once_it_disappears(self):
        # session 200 held claude's and codex's processes, then ended; a new shell of claude reuses id 200
        mixed = [claude(), group(proc(200, 100), 200, 200), group(proc(300, 200, comm="codex", agent=True), 300, 200)]
        self.t.update(snap(*mixed))
        self.t.update(snap(*mixed, group(proc(450, 1, 1 * MB), 450, 200)))
        out = self.t.update(snap(*mixed, group(proc(450, 1, 3 * MB), 450, 200)))
        self.assertEqual(out[self.claude].children_bytes, 0)  # mixed: the orphan joins nobody
        self.t.update(snap(claude()))
        self.t.update(snap(claude(), group(proc(200, 100, start=9000), 200, 200)))
        out = self.t.update(snap(claude(), group(proc(500, 1, 6 * MB), 200, 200)))
        self.assertEqual(out[self.claude].children_bytes, 6 * MB)

    def test_nested_agent_and_its_orphan_first_seen_together_join_neither_through_the_session(self):
        procs = [claude(), group(proc(200, 100), 200, 200)]
        self.t.update(snap(*procs))
        out = self.t.update(snap(*procs, group(proc(300, 200, comm="codex", agent=True), 300, 200),
                                 group(proc(400, 1, 7 * MB), 400, 200)))
        self.assertEqual(total(out, self.claude), 0)


    # AIM-3: what a session id has held over time, the id an agent was started in, reused ids

    def test_orphan_stays_out_when_the_leading_shell_execs_an_agent_after_another_agent_left(self):
        # terminal shell 200 leads session 200 and runs codex 300 there; between two samples codex leaves a
        # detached process 400 in session 200 and exits; the shell then execs claude
        shell = group(proc(200, 1), 200, 200)
        codex = group(proc(300, 200, comm="codex", agent=True), 300, 200)
        self.t.update(snap(shell, codex))
        self.t.update(snap(shell, codex))
        now_claude = group(proc(200, 1, comm="claude", agent=True), 200, 200)
        self.t.update(snap(now_claude, group(proc(400, 1, 1 * MB), 400, 200)))
        out = self.t.update(snap(now_claude, group(proc(400, 1, 3001 * MB), 400, 200)))
        self.assertEqual(total(out, ("claude", 200, 2000)), 0)

    def test_orphan_stays_out_when_a_nested_agent_left_its_starters_session_unseen(self):
        # claude's shell 200 leads session 200; between two samples it starts codex 300, codex starts daemon
        # 500 through a child that exits, then calls setsid(); the daemon stays in session 200
        shell = group(proc(200, 100), 200, 200)
        self.t.update(snap(claude(), shell))
        codex = group(proc(300, 200, comm="codex", agent=True), 300, 300)
        self.t.update(snap(claude(), shell, codex, group(proc(500, 1, 1 * MB), 500, 200)))
        out = self.t.update(snap(claude(), shell, codex, group(proc(500, 1, 4001 * MB), 500, 200)))
        self.assertEqual(total(out, self.claude), 0)

    def test_reused_session_id_does_not_join_the_old_leaders_session(self):
        # claude's shell 5000 leads session 5000 and exits; between two samples pid 5000 is handed out again
        # and leads a new session that holds an unrelated process 5100 (its leader already exited)
        self.t.update(snap(claude(), group(proc(5000, 100), 5000, 5000)))
        stranger = group(proc(5100, 1, 1 * MB, start=90000), 5100, 5000)
        self.t.update(snap(claude(), stranger), new_pids=(4900, 5200))
        stranger = group(proc(5100, 1, 2001 * MB, start=90000), 5100, 5000)
        out = self.t.update(snap(claude(), stranger), new_pids=(5200, 5300))
        self.assertEqual(total(out, self.claude), 0)

    def test_reused_session_id_check_wraps_past_pid_max(self):
        self.t.update(snap(claude(), group(proc(400, 100), 400, 400)))
        stranger = group(proc(450, 1, 1 * MB, start=90000), 450, 400)
        self.t.update(snap(claude(), stranger), new_pids=(4_194_000, 500))
        stranger = group(proc(450, 1, 7 * MB, start=90000), 450, 400)
        out = self.t.update(snap(claude(), stranger), new_pids=(500, 510))
        self.assertEqual(total(out, self.claude), 0)

    def test_job_still_joins_when_the_new_pids_do_not_cover_its_session_id(self):
        # the shell 5000 ran `nohup job &` and exited; the job 5100 is among the new pids, the id 5000 is not
        self.t.update(snap(claude(), group(proc(5000, 100), 5000, 5000)))
        self.t.update(snap(claude(), group(proc(5100, 1, 1 * MB), 5100, 5000)), new_pids=(5050, 5150))
        out = self.t.update(snap(claude(), group(proc(5100, 1, 6 * MB), 5100, 5000)), new_pids=(5150, 5160))
        self.assertEqual(out[self.claude].children_bytes, 5 * MB)

    def test_live_member_leader_keeps_its_session_id_when_the_pid_counter_passes_it(self):
        shell = group(proc(5000, 100), 5000, 5000)
        self.t.update(snap(claude(), shell))
        self.t.update(snap(claude(), shell, group(proc(5100, 1, 1 * MB), 5100, 5000)), new_pids=(4000, 6000))
        out = self.t.update(snap(claude(), shell, group(proc(5100, 1, 4 * MB), 5100, 5000)), new_pids=(6000, 6001))
        self.assertEqual(out[self.claude].children_bytes, 3 * MB)

    def test_new_shell_and_its_job_first_seen_together_inside_the_pid_range_join_in_that_sample(self):
        # claude's new shell 5000 leads session 5000 and has run `(job &)`; both are new pids
        self.t.update(snap(claude()))
        out = self.t.update(snap(claude(), group(proc(5000, 100), 5000, 5000), group(proc(5100, 1, 2 * MB), 5100, 5000)),
                            new_pids=(4000, 6000))
        self.assertEqual(out[self.claude].children_bytes, 2 * MB)

    def test_mixed_session_id_stays_mixed_when_the_pid_range_covers_it(self):
        # claude's shell 200 leads session 200 and ran codex 300 there; codex left orphan 400 and exited
        shell = group(proc(200, 100), 200, 200)
        self.t.update(snap(claude(), shell, group(proc(300, 200, comm="codex", agent=True), 300, 200)))
        self.t.update(snap(claude(), shell, group(proc(400, 1, 1 * MB), 400, 200)), new_pids=(390, 410))
        out = self.t.update(snap(claude(), shell, group(proc(400, 1, 3001 * MB), 400, 200)), new_pids=(150, 250))
        self.assertEqual(total(out, self.claude), 0)

    def test_pid_range_excludes_its_lower_bound_and_includes_its_upper_bound(self):
        # the shell 5000 ran `nohup job &` and exited; the job 5100 is new
        for new_pids, joins in (((5000, 5150), True), ((4900, 5000), False)):
            with self.subTest(new_pids=new_pids):
                t = Tracker()
                t.update(snap(claude(), group(proc(5000, 100), 5000, 5000)))
                out = t.update(snap(claude(), group(proc(5100, 1, 2 * MB), 5100, 5000)), new_pids=new_pids)
                self.assertEqual(total(out, self.claude), 2 * MB if joins else 0)

    def test_session_id_held_by_a_process_seen_at_both_samples_keeps_its_leader_inside_the_pid_range(self):
        # claude's shell 5000 ran `nohup job &` (5001) and exited; the counter then passes 5000, but 5001 was in
        # session 5000 at both samples, so the id was never free to reuse; a later orphan 5002 still joins
        self.t.update(snap(claude(), group(proc(5000, 100), 5000, 5000), group(proc(5001, 5000), 5001, 5000)))
        job = group(proc(5001, 1), 5001, 5000)
        self.t.update(snap(claude(), job))
        self.t.update(snap(claude(), job), new_pids=(4990, 5100))
        self.t.update(snap(claude(), job, group(proc(5002, 1, 1 * MB), 5002, 5000)), new_pids=(5100, 5110))
        out = self.t.update(snap(claude(), job, group(proc(5002, 1, 3001 * MB), 5002, 5000)), new_pids=(5110, 5111))
        self.assertEqual(out[self.claude].children_bytes, 3000 * MB)

    def test_history_of_an_unmixed_session_id_is_kept_inside_the_pid_range(self):
        # terminal shell 200 leads session 200 and runs codex 300 there; codex leaves a detached process 400
        # and exits while the counter passes 200; the shell then execs claude
        shell = group(proc(200, 1), 200, 200)
        self.t.update(snap(shell, group(proc(300, 200, comm="codex", agent=True), 300, 200)))
        self.t.update(snap(shell, group(proc(400, 1, 1 * MB), 400, 200)), new_pids=(150, 410))
        now_claude = group(proc(200, 1, comm="claude", agent=True), 200, 200)
        self.t.update(snap(now_claude, group(proc(400, 1, 2 * MB), 400, 200)), new_pids=(410, 411))
        out = self.t.update(snap(now_claude, group(proc(400, 1, 3001 * MB), 400, 200)), new_pids=(411, 412))
        self.assertEqual(total(out, ("claude", 200, 2000)), 0)

    # AIM-4: a leader that takes over its session id by exec, the id an agent started in, reuse inside a listing

    def test_process_running_before_its_leader_execs_an_agent_does_not_join_that_agent(self):
        # uncounted shell 170 leads session 170 and leaves a detached process 180; then it execs codex
        shell, job = group(proc(170, 1), 170, 170), group(proc(180, 1), 180, 170)
        self.t.update(snap(shell, job))
        codex = group(proc(170, 1, comm="codex", agent=True), 170, 170)
        self.t.update(snap(codex, job))
        out = self.t.update(snap(codex, group(proc(180, 1, 2000 * MB), 180, 170)))
        self.assertEqual(total(out, ("codex", 170, 1700)), 0)

    def test_process_first_seen_with_the_takeover_does_not_join(self):
        # shell 170 is seen alone; by the next sample it left 180 and exec'd codex (order unknown)
        self.t.update(snap(group(proc(170, 1), 170, 170)))
        codex = group(proc(170, 1, comm="codex", agent=True), 170, 170)
        self.t.update(snap(codex, group(proc(180, 1, 1 * MB), 180, 170)))
        out = self.t.update(snap(codex, group(proc(180, 1, 2001 * MB), 180, 170)))
        self.assertEqual(total(out, ("codex", 170, 1700)), 0)

    def test_job_started_after_the_takeover_sample_joins_the_agent(self):
        self.t.update(snap(group(proc(170, 1), 170, 170)))
        codex = group(proc(170, 1, comm="codex", agent=True), 170, 170)
        self.t.update(snap(codex))
        self.t.update(snap(codex, group(proc(190, 1, 1 * MB), 190, 170)))
        out = self.t.update(snap(codex, group(proc(190, 1, 6 * MB), 190, 170)))
        self.assertEqual(out[("codex", 170, 1700)].children_bytes, 5 * MB)

    def test_leader_first_seen_as_an_agent_keeps_its_detached_processes(self):
        codex = group(proc(170, 1, comm="codex", agent=True), 170, 170)
        self.t.update(snap(codex, group(proc(180, 1, 1 * MB), 180, 170)))
        out = self.t.update(snap(codex, group(proc(180, 1, 4 * MB), 180, 170)))
        self.assertEqual(out[("codex", 170, 1700)].children_bytes, 3 * MB)

    def test_new_session_of_an_agent_that_started_a_nested_agent_is_not_marked(self):
        # codex 300 runs in claude's shell session 200 and starts a nested codex 400 (own session); later
        # codex 300 calls setsid() and leaves a detached job 500 in its new session 300
        shell = group(proc(200, 100), 200, 200)
        nested = group(proc(400, 300, comm="codex", agent=True), 400, 400)
        self.t.update(snap(claude(), shell, group(proc(300, 200, comm="codex", agent=True), 300, 200), nested))
        moved = group(proc(300, 200, comm="codex", agent=True), 300, 300)
        self.t.update(snap(claude(), shell, moved, nested, group(proc(500, 1, 1 * MB), 500, 300)))
        out = self.t.update(snap(claude(), shell, moved, nested, group(proc(500, 1, 6 * MB), 500, 300)))
        self.assertEqual(out[("codex", 300, 3000)].children_bytes, 5 * MB)

    def test_id_freed_during_the_listing_is_reused_when_its_old_member_is_gone_after_it(self):
        # claude's shell 5000 leads session 5000 with a member 4999; during the next listing 4999 is listed,
        # then exits, session 5000 ends, pid 5000 is handed out again and the stranger 5100 is listed
        member = group(proc(4999, 5000), 4999, 5000)
        self.t.update(snap(claude(), group(proc(5000, 100), 5000, 5000), member))
        stranger = group(proc(5100, 1, 1 * MB, start=90000), 5100, 5000)
        gone = lambda pid, start, sid: False
        self.t.update(snap(claude(), member, stranger), new_pids=(4990, 5200), still_holds=gone)
        stranger = group(proc(5100, 1, 2001 * MB, start=90000), 5100, 5000)
        out = self.t.update(snap(claude(), stranger), new_pids=(5200, 5300), still_holds=gone)
        self.assertEqual(total(out, self.claude), 0)

    def test_id_still_held_after_the_listing_keeps_its_leader(self):
        # the shell 5000 ran `nohup job &` (5001) and exited; 5001 still holds session 5000 after the listing
        self.t.update(snap(claude(), group(proc(5000, 100), 5000, 5000), group(proc(5001, 5000), 5001, 5000)))
        job = group(proc(5001, 1), 5001, 5000)
        held = lambda pid, start, sid: (pid, start, sid) == (5001, 50010, 5000)
        self.t.update(snap(claude(), job), still_holds=held)
        self.t.update(snap(claude(), job), new_pids=(4990, 5100), still_holds=held)
        self.t.update(snap(claude(), job, group(proc(5002, 1, 1 * MB), 5002, 5000)), new_pids=(5100, 5110),
                      still_holds=held)
        out = self.t.update(snap(claude(), job, group(proc(5002, 1, 3001 * MB), 5002, 5000)), new_pids=(5110, 5111),
                            still_holds=held)
        self.assertEqual(out[self.claude].children_bytes, 3000 * MB)

    def test_every_id_counts_as_possibly_reused_when_the_range_end_is_unknown(self):
        # the counter could not be read after the listing: the shell 5000 is gone and 5100 is new
        self.t.update(snap(claude(), group(proc(5000, 100), 5000, 5000)))
        stranger = group(proc(5100, 1, 1 * MB, start=90000), 5100, 5000)
        self.t.update(snap(claude(), stranger), new_pids=(9000, None))
        out = self.t.update(snap(claude(), group(proc(5100, 1, 9 * MB, start=90000), 5100, 5000)),
                            new_pids=(9100, 9200))
        self.assertEqual(total(out, self.claude), 0)

    def test_held_id_keeps_its_leader_when_the_range_end_is_unknown(self):
        self.t.update(snap(claude(), group(proc(5000, 100), 5000, 5000), group(proc(5001, 5000), 5001, 5000)))
        job = group(proc(5001, 1), 5001, 5000)
        self.t.update(snap(claude(), job))
        self.t.update(snap(claude(), job, group(proc(5002, 1, 1 * MB), 5002, 5000)), new_pids=(9000, None))
        out = self.t.update(snap(claude(), job, group(proc(5002, 1, 4 * MB), 5002, 5000)), new_pids=(9100, 9200))
        self.assertEqual(out[self.claude].children_bytes, 3 * MB)

    def test_reused_id_with_a_new_leader_of_the_same_pid_is_not_held(self):
        # claude's shell 5000 leads session 5000 and exits; pid 5000 is handed out again (new start) and
        # leads a stranger's session holding 5100
        self.t.update(snap(claude(), group(proc(5000, 100, start=50000), 5000, 5000)))
        leader = group(proc(5000, 1, start=90000), 5000, 5000)
        self.t.update(snap(claude(), leader, group(proc(5100, 5000, 1 * MB, start=90001), 5100, 5000)),
                      new_pids=(4990, 5200))
        out = self.t.update(snap(claude(), leader, group(proc(5100, 5000, 9 * MB, start=90001), 5100, 5000)),
                            new_pids=(5200, 5300))
        self.assertEqual(total(out, self.claude), 0)

    def test_starting_id_that_ended_and_was_reused_marks_nothing(self):
        # claude's shell 200 starts codex 400 (own session); session 200 ends; pid 200 later leads a new claude
        # shell whose `nohup job &` 210 stays in session 200
        codex = group(proc(400, 200, comm="codex", agent=True), 400, 400)
        self.t.update(snap(claude(), group(proc(200, 100), 200, 200), codex))
        codex = group(proc(400, 1, comm="codex", agent=True), 400, 400)
        self.t.update(snap(claude(), codex))
        shell = group(proc(200, 100, start=9000), 200, 200)
        self.t.update(snap(claude(), codex, shell))
        self.t.update(snap(claude(), codex, group(proc(210, 1, 1 * MB, start=9100), 210, 200)))
        out = self.t.update(snap(claude(), codex, group(proc(210, 1, 6 * MB, start=9100), 210, 200)))
        self.assertEqual(out[self.claude].children_bytes, 5 * MB)

    def test_agent_first_seen_without_its_parent_marks_no_id_later(self):
        # codex 300 is first seen with its parent 77 not listed; later a new process 77 shows in claude's shell
        # session 200, whose `nohup job &` 210 then joins claude
        codex = group(proc(300, 77, comm="codex", agent=True), 300, 300)
        shell = group(proc(200, 100), 200, 200)
        self.t.update(snap(claude(), shell, codex))
        self.t.update(snap(claude(), shell, codex, group(proc(77, 200, start=9000), 77, 200)))
        self.t.update(snap(claude(), codex, group(proc(77, 200, start=9000), 77, 200),
                           group(proc(210, 1, 1 * MB, start=9100), 210, 200)))
        out = self.t.update(snap(claude(), codex, group(proc(77, 200, start=9000), 77, 200),
                                 group(proc(210, 1, 6 * MB, start=9100), 210, 200)))
        self.assertEqual(out[self.claude].children_bytes, 5 * MB)

    def test_reused_id_is_rechecked_also_when_the_range_end_is_unknown(self):
        # as in the listing case, but the counter could not be read after the listing
        member = group(proc(4999, 5000), 4999, 5000)
        self.t.update(snap(claude(), group(proc(5000, 100), 5000, 5000), member))
        gone = lambda pid, start, sid: False
        self.t.update(snap(claude(), member, group(proc(5100, 1, 1 * MB, start=90000), 5100, 5000)),
                      new_pids=(9000, None), still_holds=gone)
        out = self.t.update(snap(claude(), group(proc(5100, 1, 2001 * MB, start=90000), 5100, 5000)),
                            new_pids=(9100, 9200), still_holds=gone)
        self.assertEqual(total(out, self.claude), 0)

    def test_one_holder_still_there_after_the_listing_is_enough(self):
        # jobs 5001 and 5003 of claude's exited shell 5000 hold session 5000; 5001 exits during the listing
        self.t.update(snap(claude(), group(proc(5000, 100), 5000, 5000), group(proc(5001, 5000), 5001, 5000),
                           group(proc(5003, 5000), 5003, 5000)))
        jobs = [group(proc(5001, 1), 5001, 5000), group(proc(5003, 1), 5003, 5000)]
        self.t.update(snap(claude(), *jobs))
        held = lambda pid, start, sid: pid == 5003
        self.t.update(snap(claude(), *jobs, group(proc(5002, 1, 1 * MB), 5002, 5000)), new_pids=(4990, 5100),
                      still_holds=held)
        out = self.t.update(snap(claude(), jobs[1], group(proc(5002, 1, 4 * MB), 5002, 5000)), new_pids=(5100, 5101),
                            still_holds=held)
        self.assertEqual(out[self.claude].children_bytes, 3 * MB)

    def test_job_of_a_child_shell_started_before_the_takeover_does_not_join(self):
        # shell 170 has a child shell 175 leading session 175 with a detached job 180; then 170 execs codex
        child, job = group(proc(175, 170), 175, 175), group(proc(180, 1), 180, 175)
        self.t.update(snap(group(proc(170, 1), 170, 170), child, job))
        codex = group(proc(170, 1, comm="codex", agent=True), 170, 170)
        self.t.update(snap(codex, child, job))
        out = self.t.update(snap(codex, child, group(proc(180, 1, 2000 * MB), 180, 175)))
        self.assertEqual(out[("codex", 170, 1700)].children_bytes, 0)

    def test_agent_that_execs_another_agent_leaves_earlier_processes_out(self):
        # codex 170 leads session 170 with a detached process 180; codex then execs claude
        job = group(proc(180, 1), 180, 170)
        self.t.update(snap(group(proc(170, 1, comm="codex", agent=True), 170, 170), job))
        now_claude = group(proc(170, 1, comm="claude", agent=True), 170, 170)
        self.t.update(snap(now_claude, job))
        out = self.t.update(snap(now_claude, group(proc(180, 1, 2000 * MB), 180, 170)))
        self.assertEqual(total(out, ("claude", 170, 1700)), 0)

    def test_recheck_reads_only_processes_holding_an_id_with_a_leader_record(self):
        shell, outside = group(proc(5000, 100), 5000, 5000), group(proc(7000, 100), 7000, 7000)
        others = [group(proc(6000 + i, 1), 6000 + i, 6000 + i) for i in range(50)]
        self.t.update(snap(claude(), shell, outside, *others))
        asked = []
        self.t.update(snap(claude(), shell, outside, *others), new_pids=(4990, 6100),
                      still_holds=lambda pid, start, sid: asked.append(sid) or True)
        self.assertEqual(set(asked), {5000})

    def test_mixed_history_survives_the_pid_range_for_a_process_first_seen_after_a_takeover(self):
        # terminal shell 200 ran codex 300 in session 200; codex exits leaving 400 while the counter passes 200;
        # the shell execs claude; later 400 starts 410 in session 200
        shell = group(proc(200, 1), 200, 200)
        self.t.update(snap(shell, group(proc(300, 200, comm="codex", agent=True), 300, 200)))
        orphan = group(proc(400, 1), 400, 200)
        self.t.update(snap(shell, orphan), new_pids=(150, 410))
        now_claude = group(proc(200, 1, comm="claude", agent=True), 200, 200)
        self.t.update(snap(now_claude, orphan), new_pids=(410, 411))
        self.t.update(snap(now_claude, orphan, group(proc(410, 400, 1 * MB), 410, 200)), new_pids=(411, 412))
        out = self.t.update(snap(now_claude, orphan, group(proc(410, 400, 3001 * MB), 410, 200)), new_pids=(412, 413))
        self.assertEqual(total(out, ("claude", 200, 2000)), 0)

    def test_job_first_seen_when_an_agent_execs_another_agent_joins_neither(self):
        # codex 170 leads session 170; by the next sample it left 180 there and exec'd claude
        self.t.update(snap(group(proc(170, 1, comm="codex", agent=True), 170, 170)))
        now_claude = group(proc(170, 1, comm="claude", agent=True), 170, 170)
        self.t.update(snap(now_claude, group(proc(180, 1, 1 * MB), 180, 170)))
        out = self.t.update(snap(now_claude, group(proc(180, 1, 2001 * MB), 180, 170)))
        self.assertEqual(sum(d.total for d in out.values()), 0)

    def test_job_in_a_child_shell_session_first_seen_when_its_agent_execs_another_joins_no_session(self):
        # claude 160's shell 170 leads session 170; by the next sample a job 180 is there and claude exec'd codex
        shell = group(proc(170, 160), 170, 170)
        self.t.update(snap(group(proc(160, 1, comm="claude", agent=True), 160, 160), shell))
        codex = group(proc(160, 1, comm="codex", agent=True), 160, 160)
        self.t.update(snap(codex, shell, group(proc(180, 1, 1 * MB), 180, 170)))
        out = self.t.update(snap(codex, shell, group(proc(180, 1, 2001 * MB), 180, 170)))
        self.assertEqual(sum(d.total for d in out.values()), 0)

    def test_starting_id_that_ended_is_not_read_again_from_a_new_parent(self):
        # codex 400 was started in shell 200's session; the shell exits and codex is reparented to claude 100,
        # which leads session 100; a later detached job 110 of claude's in session 100 joins claude
        lead = group(claude(), 100, 100)
        self.t.update(snap(lead, group(proc(200, 1), 200, 200), group(proc(400, 200, comm="codex", agent=True), 400, 400)))
        codex = group(proc(400, 100, comm="codex", agent=True), 400, 400)
        self.t.update(snap(lead, codex))
        self.t.update(snap(lead, codex, group(proc(110, 1, 1 * MB, start=9100), 110, 100)))
        out = self.t.update(snap(lead, codex, group(proc(110, 1, 6 * MB, start=9100), 110, 100)))
        self.assertEqual(out[self.claude].children_bytes, 5 * MB)

    def test_process_running_before_a_takeover_stays_out_after_the_agent_exits(self):
        # shell 170 leads session 170 with a detached 180; 170 execs codex; codex then exits, 180 stays
        job = group(proc(180, 1), 180, 170)
        self.t.update(snap(group(proc(170, 1), 170, 170), job))
        self.t.update(snap(group(proc(170, 1, comm="codex", agent=True), 170, 170), job))
        self.t.update(snap(group(proc(180, 1, 1000 * MB), 180, 170)))
        out = self.t.update(snap(group(proc(180, 1, 3000 * MB), 180, 170)))
        self.assertEqual(sum(d.total for d in out.values()), 0)

    def test_process_first_seen_with_a_takeover_stays_out_after_the_agent_exits(self):
        self.t.update(snap(group(proc(170, 1), 170, 170)))
        self.t.update(snap(group(proc(170, 1, comm="codex", agent=True), 170, 170), group(proc(180, 1, 1 * MB), 180, 170)))
        self.t.update(snap(group(proc(180, 1, 1000 * MB), 180, 170)))
        out = self.t.update(snap(group(proc(180, 1, 3000 * MB), 180, 170)))
        self.assertEqual(sum(d.total for d in out.values()), 0)

    def test_worker_of_a_process_left_out_by_a_takeover_stays_out_with_it(self):
        # 180 was running before shell 170 exec'd codex; later 180 forks worker 200 in session 170
        job = group(proc(180, 1), 180, 170)
        codex = group(proc(170, 1, comm="codex", agent=True), 170, 170)
        self.t.update(snap(group(proc(170, 1), 170, 170), job))
        self.t.update(snap(codex, job))
        self.t.update(snap(codex, job, group(proc(200, 180, 1 * MB), 200, 170)))
        out = self.t.update(snap(codex, job, group(proc(200, 180, 2001 * MB), 200, 170)))
        self.assertEqual(sum(d.total for d in out.values()), 0)

    def test_old_leader_listed_before_its_id_was_reused_does_not_lead_it_again(self):
        # claude's shell 5000 leads session 5000; the next listing shows it, then it exits, pid 5000 is handed
        # out again and the stranger 5100 is listed; the re-check finds the shell gone
        shell = group(proc(5000, 100), 5000, 5000)
        self.t.update(snap(claude(), shell))
        gone = lambda pid, start, sid: False
        self.t.update(snap(claude(), shell, group(proc(5100, 1, 1 * MB, start=90000), 5100, 5000)),
                      new_pids=(4990, 5200), still_holds=gone)
        out = self.t.update(snap(claude(), group(proc(5100, 1, 2001 * MB, start=90000), 5100, 5000)),
                            new_pids=(5200, 5300), still_holds=gone)
        self.assertEqual(total(out, self.claude), 0)

    def test_mixed_history_survives_the_pid_range_for_an_orphan_first_seen_after_a_takeover(self):
        # terminal shell 200 ran codex 300 in session 200; codex exits while the counter passes 200; the shell
        # execs claude; codex's detached 400 shows, then forks 410 and exits, leaving 410 alone in session 200
        shell = group(proc(200, 1), 200, 200)
        self.t.update(snap(shell, group(proc(300, 200, comm="codex", agent=True), 300, 200)))
        self.t.update(snap(shell), new_pids=(150, 410))
        now_claude = group(proc(200, 1, comm="claude", agent=True), 200, 200)
        self.t.update(snap(now_claude, group(proc(400, 1), 400, 200)), new_pids=(410, 411))
        self.t.update(snap(now_claude, group(proc(410, 1, 1 * MB), 410, 200)), new_pids=(411, 412))
        out = self.t.update(snap(now_claude, group(proc(410, 1, 3001 * MB), 410, 200)), new_pids=(412, 413))
        self.assertEqual(total(out, ("claude", 200, 2000)), 0)

    # AIM-5: workers of a left-out process, a leader gone before its re-check, parentage across pid reuse

    def takeover_with_left_out_job(self):
        # uncounted shell 170 leads session 170 with a detached 180; then 170 execs codex
        job = group(proc(180, 1), 180, 170)
        codex = group(proc(170, 1, comm="codex", agent=True), 170, 170)
        self.t.update(snap(group(proc(170, 1), 170, 170), job))
        self.t.update(snap(codex, job))
        return codex, job

    def test_worker_of_a_left_out_process_that_then_exits_does_not_join(self):
        # 180 forks 200 and exits before the next sample: 200 is first seen with no parent
        codex, _ = self.takeover_with_left_out_job()
        self.t.update(snap(codex, group(proc(200, 1, 1 * MB), 200, 170)))
        out = self.t.update(snap(codex, group(proc(200, 1, 2001 * MB), 200, 170)))
        self.assertEqual(sum(d.total for d in out.values()), 0)

    def test_worker_a_left_out_process_starts_through_a_short_lived_shell_does_not_join(self):
        # 180 runs `sh -c 'worker &'`; the shell exits before the sample: the worker 210 has no parent
        codex, job = self.takeover_with_left_out_job()
        self.t.update(snap(codex, job, group(proc(210, 1, 1 * MB), 210, 170)))
        out = self.t.update(snap(codex, job, group(proc(210, 1, 2001 * MB), 210, 170)))
        self.assertEqual(sum(d.total for d in out.values()), 0)

    def test_worker_of_a_process_first_seen_with_the_takeover_does_not_join_after_it_exits(self):
        # shell 170 is seen alone; by the next sample it left 180 and exec'd codex; 180 then forks 200 and exits
        self.t.update(snap(group(proc(170, 1), 170, 170)))
        codex = group(proc(170, 1, comm="codex", agent=True), 170, 170)
        self.t.update(snap(codex, group(proc(180, 1), 180, 170)))
        self.t.update(snap(codex, group(proc(200, 1, 1 * MB), 200, 170)))
        out = self.t.update(snap(codex, group(proc(200, 1, 2001 * MB), 200, 170)))
        self.assertEqual(sum(d.total for d in out.values()), 0)

    def test_worker_left_in_a_child_shell_session_does_not_join(self):
        # shell 170's child shell 175 leads session 175 with a detached 180; 170 execs codex; 180 forks 200 and
        # exits, leaving 200 alone in session 175
        child = group(proc(175, 170), 175, 175)
        self.t.update(snap(group(proc(170, 1), 170, 170), child, group(proc(180, 1), 180, 175)))
        codex = group(proc(170, 1, comm="codex", agent=True), 170, 170)
        self.t.update(snap(codex, child, group(proc(180, 1), 180, 175)))
        self.t.update(snap(codex, child, group(proc(200, 1, 1 * MB), 200, 175)))
        out = self.t.update(snap(codex, child, group(proc(200, 1, 2001 * MB), 200, 175)))
        self.assertEqual(sum(d.total for d in out.values()), 0)

    def test_orphan_the_agent_leaves_in_a_closed_id_is_not_counted(self):
        # accepted by the intent: codex itself leaves 190 behind (through a shell that exited) in session 170
        codex, job = self.takeover_with_left_out_job()
        self.t.update(snap(codex, job, group(proc(190, 1, 1 * MB), 190, 170)))
        out = self.t.update(snap(codex, job, group(proc(190, 1, 6 * MB), 190, 170)))
        self.assertEqual(sum(d.total for d in out.values()), 0)

    def test_direct_child_of_the_agent_is_counted_in_a_closed_id(self):
        codex, job = self.takeover_with_left_out_job()
        self.t.update(snap(codex, job, group(proc(190, 170, 1 * MB), 190, 170)))
        out = self.t.update(snap(codex, job, group(proc(190, 170, 6 * MB), 190, 170)))
        self.assertEqual(out[("codex", 170, 1700)].children_bytes, 5 * MB)

    def test_child_that_left_a_closed_id_keeps_counting(self):
        # codex's direct child 190 joins, then is reparented when its parent's shell exits; it stays a member
        codex, job = self.takeover_with_left_out_job()
        self.t.update(snap(codex, job, group(proc(190, 170, 1 * MB), 190, 170)))
        self.t.update(snap(codex, job, group(proc(190, 1, 2 * MB), 190, 170)))
        out = self.t.update(snap(codex, job, group(proc(190, 1, 7 * MB), 190, 170)))
        self.assertEqual(out[("codex", 170, 1700)].children_bytes, 5 * MB)

    def test_other_ids_of_the_session_stay_open_after_a_closing(self):
        # with session 170 closed, codex starts shell 300 (own session 300), which leaves a detached 310 and exits
        codex, job = self.takeover_with_left_out_job()
        self.t.update(snap(codex, job, group(proc(300, 170), 300, 300)))
        self.t.update(snap(codex, job, group(proc(310, 1, 1 * MB), 310, 300)))
        out = self.t.update(snap(codex, job, group(proc(310, 1, 6 * MB), 310, 300)))
        self.assertEqual(out[("codex", 170, 1700)].children_bytes, 5 * MB)

    def test_a_closing_saves_nothing_new(self):
        codex, job = self.takeover_with_left_out_job()
        self.t.update(snap(codex, job))
        self.assertEqual(self.t.export(), {170: {("codex", 170, 1700)}})

    def lead(self):
        return group(claude(), 100, 100)

    def new_shell_with_a_job(self, job_start, holds, listed_at=60000, **listing):
        # claude starts shell 5000 (own session 5000) with a job 5001; both are new in this listing; the shell
        # exits between the listing and the re-check; later a detached 5002 shows in session 5000
        lead = self.lead()
        self.t.update(snap(lead))
        shell = group(proc(5000, 100, start=50000), 5000, 5000)
        job = group(proc(5001, 5000, start=job_start), 5001, 5000)
        self.t.update(snap(lead, shell, job), new_pids=(4990, 5100), still_holds=holds(lead, job),
                      listed_at=listed_at, **listing)
        job = group(proc(5001, 1, start=job_start), 5001, 5000)
        late = lambda w: group(proc(5002, 1, w, start=150010), 5002, 5000)
        stamp = {} if listed_at is None else {"listed_at": 160000}
        self.t.update(snap(lead, job, late(1 * MB)), new_pids=(5100, 5110), still_holds=alive(lead, job, late(0)),
                      **stamp)
        stamp = {} if listed_at is None else {"listed_at": 166000}
        return self.t.update(snap(lead, job, late(4 * MB)), new_pids=(5110, 5111),
                             still_holds=alive(lead, job, late(0)), **stamp)

    def test_leader_gone_before_its_recheck_leads_its_id_while_an_older_holder_keeps_it(self):
        out = self.new_shell_with_a_job(50010, lambda lead, job: alive(lead, job))
        self.assertEqual(out[self.claude].children_bytes, 3 * MB)

    def test_holder_started_in_the_tick_the_listing_began_does_not_keep_the_id(self):
        out = self.new_shell_with_a_job(60000, lambda lead, job: alive(lead, job))
        self.assertEqual(out[self.claude].children_bytes, 0)

    def test_holder_gone_at_the_recheck_does_not_keep_the_id(self):
        # only claude, in its own session 100, is still there: a holder of another id proves nothing
        out = self.new_shell_with_a_job(50010, lambda lead, job: alive(lead))
        self.assertEqual(out[self.claude].children_bytes, 0)

    def test_without_the_listing_start_only_the_leader_itself_keeps_its_id(self):
        out = self.new_shell_with_a_job(50010, lambda lead, job: alive(lead, job), listed_at=None)
        self.assertEqual(out[self.claude].children_bytes, 0)

    def test_holder_started_after_the_listing_began_does_not_keep_a_reused_id(self):
        # claude's shell 5000 is listed, then exits; pid 5000 is handed out again to a stranger's session,
        # whose 5100 is listed and still holds the id at the re-check
        lead, shell = self.lead(), group(proc(5000, 100), 5000, 5000)
        self.t.update(snap(lead, shell))
        stranger = lambda w: group(proc(5100, 1, w, start=90000), 5100, 5000)
        self.t.update(snap(lead, shell, stranger(1 * MB)), new_pids=(4990, 5200),
                      still_holds=alive(lead, stranger(0)), listed_at=80000)
        out = self.t.update(snap(lead, stranger(2001 * MB)), new_pids=(5200, 5300),
                            still_holds=alive(lead, stranger(0)), listed_at=96000)
        self.assertEqual(total(out, self.claude), 0)

    def member_with_new_child(self, child_sid, gone, new_pids, recheck=True, moved=False, **listing):
        # claude 100 leads session 100 with a child 5000; the next listing shows 5000 and a new 5150 whose parent
        # pid is 5000; returns the deltas of that sample and of the next one
        lead, member = self.lead(), group(proc(5000, 100, start=50000), 5000, 100)
        self.t.update(snap(lead, member))
        child = lambda w, ppid=5000: group(proc(5150, ppid, w, start=96010), 5150, child_sid)
        later = [] if gone else [member]
        if gone and child_sid == 5000:  # pid 5000 now leads the stranger's session 5000
            later = [group(proc(5000, 1, start=96000), 5000, 5000)]
        if moved:  # the member called setsid() between the listing and the re-check
            later = [group(member, 5000, 5000)]
        holds = alive(lead, *later, child(0)) if recheck else None
        stamp = {"listed_at": 95000} if recheck else {}
        out2 = self.t.update(snap(lead, member, child(1 * MB)), new_pids=new_pids, still_holds=holds, **stamp,
                             **listing)
        ppid = 5000 if later else 1
        stamp = {"listed_at": 101000} if recheck else {}
        out3 = self.t.update(snap(lead, *later, child(2001 * MB, ppid)), new_pids=(5300, 5400), still_holds=holds,
                             **stamp)
        return out2, out3

    def test_child_of_a_reused_parent_pid_does_not_join_the_old_member(self):
        # 5000 exits during the listing; pid 5000 is handed out to a stranger, whose child 5150 is listed
        out2, out3 = self.member_with_new_child(5000, gone=True, new_pids=(4990, 5200))
        self.assertEqual((total(out2, self.claude), total(out3, self.claude)), (0, 0))

    def test_child_of_a_parent_still_there_after_the_listing_joins(self):
        out2, out3 = self.member_with_new_child(100, gone=False, new_pids=(4990, 5200))
        self.assertEqual((out2[self.claude].children_bytes, out3[self.claude].children_bytes), (1 * MB, 2000 * MB))

    def test_child_of_a_parent_outside_the_pid_range_joins(self):
        # the parent's pid was not handed out since the last sample, so it was not reused: 5150 is its child
        out2, out3 = self.member_with_new_child(100, gone=True, new_pids=(5100, 5200))
        self.assertEqual((out2[self.claude].children_bytes, out3[self.claude].children_bytes), (1 * MB, 2000 * MB))

    def test_child_of_a_member_gone_at_the_recheck_counts_from_the_next_sample(self):
        # 5150 is 5000's real child in claude's session 100; 5000 exits in that moment: 5150 joins nobody in that
        # sample, not even through the id claude leads, and joins through it at the next one
        out2, out3 = self.member_with_new_child(100, gone=True, new_pids=(4990, 5200))
        self.assertEqual((out2[self.claude].children_bytes, out3[self.claude].children_bytes), (0, 2000 * MB))

    def test_child_of_an_agent_gone_at_the_recheck_does_not_join_the_id_it_was_left_in(self):
        # found by the fuzz: claude's shell 70 (session 7, which claude leads) starts codex 190 and exits; codex
        # forks 200 in session 7, calls setsid() and exits after it is listed: 200 is codex's, not claude's
        lead = group(proc(7, 1, comm="claude", agent=True, start=1005), 7, 7)
        self.t.update(snap(lead), new_pids=None)
        codex = group(proc(190, 1, comm="codex", agent=True, start=1018), 190, 190)
        child = lambda w: group(proc(200, 190, w, start=1018), 200, 7)
        out = self.t.update(snap(lead, codex, child(1 * MB)), new_pids=(110, 220), still_holds=alive(lead, child(0)),
                            listed_at=1022)
        self.assertEqual(out[("claude", 7, 1005)].children_bytes, 0)

    def test_child_of_a_member_gone_at_the_recheck_in_an_unled_id_is_matched_again_next_sample(self):
        # 5150 is the new child of claude's member 5000 in session 4000, which no member leads; the re-check cannot
        # read 5000 (a transient read error counts as gone); at the next sample both are listed again: 5150 joins
        lead, member = self.lead(), group(proc(5000, 100, start=50000), 5000, 4000)
        self.t.update(snap(lead, member))
        child = lambda w: group(proc(5150, 5000, w, start=96010), 5150, 4000)
        self.t.update(snap(lead, member, child(1 * MB)), new_pids=(4990, 5200), still_holds=alive(lead, child(0)),
                      listed_at=95000)
        self.t.update(snap(lead, member, child(2 * MB)), new_pids=(5300, 5400),
                      still_holds=alive(lead, member, child(0)), listed_at=101000)
        out = self.t.update(snap(lead, member, child(7 * MB)), new_pids=(5400, 5500),
                            still_holds=alive(lead, member, child(0)), listed_at=107000)
        self.assertEqual(out[self.claude].children_bytes, 5 * MB)

    def test_child_of_a_parent_in_the_range_joins_without_a_recheck(self):
        out2, _ = self.member_with_new_child(5150, gone=True, new_pids=(4990, 5200), recheck=False)
        self.assertEqual(out2[self.claude].children_bytes, 1 * MB)

    def test_child_seen_before_its_parent_joined_joins_when_the_parent_is_gone_at_the_recheck(self):
        # shell 170 with a child 175 and grandchild 180; 170 execs codex while 175 exits after the listing:
        # 180 was already 175's child at the earlier sample, so its parent is the listed 175
        self.t.update(snap(group(proc(170, 1), 170, 170), group(proc(175, 170), 175, 170),
                           group(proc(180, 175), 180, 170)))
        codex = group(proc(170, 1, comm="codex", agent=True), 170, 170)
        grandchild = lambda w, ppid=175: group(proc(180, ppid, w), 180, 170)
        self.t.update(snap(codex, group(proc(175, 170), 175, 170), grandchild(1 * MB)), new_pids=(170, 200),
                      still_holds=alive(codex, grandchild(0)), listed_at=99000)
        out = self.t.update(snap(codex, grandchild(2001 * MB, 1)), new_pids=(200, 210),
                            still_holds=alive(codex, grandchild(0, 1)), listed_at=105000)
        self.assertEqual(out[("codex", 170, 1700)].children_bytes, 2000 * MB)

    def test_listed_parent_that_started_after_its_child_is_not_its_parent(self):
        # a stranger 5000 (own session) has a child 4000 in session 4000; in the next listing 4000 is listed,
        # then 5000 exits and pid 5000 goes to claude's new child, listed after it and alive at the re-check
        lead = self.lead()
        stranger_child = lambda w, ppid=5000: group(proc(4000, ppid, w, start=50010), 4000, 4000)
        self.t.update(snap(lead, group(proc(5000, 1, start=50000), 5000, 5000), stranger_child(0)))
        mine = group(proc(5000, 100, start=95003), 5000, 100)
        self.t.update(snap(lead, stranger_child(1 * MB), mine), new_pids=(4990, 5200),
                      still_holds=alive(lead, mine, stranger_child(0)), listed_at=95000)
        out = self.t.update(snap(lead, stranger_child(2001 * MB, 1), mine), new_pids=(5200, 5300),
                            still_holds=alive(lead, mine, stranger_child(0, 1)), listed_at=101000)
        self.assertEqual(total(out, self.claude), 0)

    def test_new_child_in_another_session_than_its_live_parent_joins(self):
        # claude's member 5000 (session 100) is alive after the listing; its new child 5150 called setsid()
        lead, member = self.lead(), group(proc(5000, 100, start=50000), 5000, 100)
        self.t.update(snap(lead, member))
        child = group(proc(5150, 5000, 1 * MB, start=96010), 5150, 5150)
        out = self.t.update(snap(lead, member, child), new_pids=(4990, 5200), still_holds=alive(lead, member, child),
                            listed_at=95000)
        self.assertEqual(out[self.claude].children_bytes, 1 * MB)

    def same_tick(self, parent_start, listed_at):
        # a stranger 5000 (own session) forks 4000 (session 4000) in the tick its own start; 4000 is listed, then
        # 5000 exits and pid 5000 goes to claude's new child, started in that same tick and listed after
        lead = self.lead()
        self.t.update(snap(lead))
        other = lambda w, ppid=5000: group(proc(4000, ppid, w, start=parent_start), 4000, 4000)
        mine = group(proc(5000, 100, start=parent_start), 5000, 100)
        self.t.update(snap(lead, other(1 * MB), mine), new_pids=(3990, 5200),
                      still_holds=alive(lead, mine, other(0)), listed_at=listed_at)
        return self.t.update(snap(lead, other(2001 * MB, 1), mine), new_pids=(5200, 5300),
                             still_holds=alive(lead, mine, other(0, 1)), listed_at=listed_at + 6000)

    def test_parent_and_child_of_the_same_tick_during_the_listing_are_not_matched(self):
        out = self.same_tick(95003, 95000)
        self.assertEqual(total(out, self.claude), 0)

    def test_parent_and_child_of_the_same_tick_before_the_listing_are_matched(self):
        # both started before the listing began, so pid 5000 was not handed out during it: 4000 is its child
        out = self.same_tick(95003, 96000)
        self.assertEqual(out[self.claude].children_bytes, 2000 * MB)

    def test_child_of_an_agent_gone_at_the_recheck_stays_out_of_the_id_later(self):
        # code review 1, MAJOR 1: the same, one sample on, when the child has been reparented to init
        lead = group(proc(7, 1, comm="claude", agent=True, start=1005), 7, 7)
        init = group(proc(1, 0, start=0), 1, 1)
        self.t.update(snap(init, lead), new_pids=None)
        codex = group(proc(190, 1, comm="codex", agent=True, start=1018), 190, 190)
        child = lambda w, ppid=190: group(proc(200, ppid, w, start=1018), 200, 7)
        self.t.update(snap(init, lead, codex, child(1 * MB)), new_pids=(110, 220),
                      still_holds=alive(init, lead, child(0)), listed_at=1022)
        out = self.t.update(snap(init, lead, child(2001 * MB, 1)), new_pids=(220, 230),
                            still_holds=alive(init, lead, child(0, 1)), listed_at=7022)
        self.assertEqual(out[("claude", 7, 1005)].children_bytes, 0)

    def test_closed_id_stays_closed_after_the_agent_exits(self):
        # codex exits; later 180 forks 200 and exits too, leaving 200 alone in session 170
        codex, job = self.takeover_with_left_out_job()
        self.t.update(snap(job))
        self.t.update(snap(group(proc(200, 1, 1 * MB), 200, 170)))
        out = self.t.update(snap(group(proc(200, 1, 2001 * MB), 200, 170)))
        self.assertEqual(sum(d.total for d in out.values()), 0)

    def test_closing_with_init_listed(self):
        # in a real listing the left-out job's parent, init, is listed too
        init = group(proc(1, 0, start=0), 1, 1)
        job = group(proc(180, 1), 180, 170)
        codex = group(proc(170, 1, comm="codex", agent=True), 170, 170)
        self.t.update(snap(init, group(proc(170, 1), 170, 170), job))
        self.t.update(snap(init, codex, job))
        self.t.update(snap(init, codex, group(proc(200, 1, 1 * MB), 200, 170)))
        out = self.t.update(snap(init, codex, group(proc(200, 1, 2001 * MB), 200, 170)))
        self.assertEqual(sum(d.total for d in out.values()), 0)

    def test_live_new_leader_in_the_range_leads_its_id_with_the_tick_given(self):
        # the shell started in the tick the listing began, so only its own re-check can vouch for the id
        lead = self.lead()
        self.t.update(snap(lead))
        shell = group(proc(5000, 100, start=60000), 5000, 5000)
        self.t.update(snap(lead, shell), new_pids=(4990, 5100), still_holds=alive(lead, shell), listed_at=60000)
        # the shell then exits; a detached 5002 it left shows in session 5000 (the shell's record must be there)
        late = lambda w: group(proc(5002, 1, w, start=150010), 5002, 5000)
        self.t.update(snap(lead, late(1 * MB)), new_pids=(5100, 5110), still_holds=alive(lead, late(0)),
                      listed_at=160000)
        out = self.t.update(snap(lead, late(4 * MB)), new_pids=(5110, 5111), still_holds=alive(lead, late(0)),
                            listed_at=166000)
        self.assertEqual(out[self.claude].children_bytes, 3 * MB)

    def test_parent_and_child_of_the_tick_the_listing_began_are_not_matched(self):
        out = self.same_tick(95000, 95000)
        self.assertEqual(total(out, self.claude), 0)

    def test_listed_parent_that_started_after_its_child_is_not_its_parent_without_a_range(self):
        # the counter could not be read: there is no pid range, and still a parent never starts after its child
        lead = self.lead()
        stranger_child = lambda w, ppid=5000: group(proc(4000, ppid, w, start=50010), 4000, 4000)
        self.t.update(snap(lead, group(proc(5000, 1, start=50000), 5000, 5000), stranger_child(0)))
        mine = group(proc(5000, 100, start=95003), 5000, 100)
        self.t.update(snap(lead, stranger_child(1 * MB), mine))
        out = self.t.update(snap(lead, stranger_child(2001 * MB, 1), mine))
        self.assertEqual(total(out, self.claude), 0)

    # AIM-6: the id a process was in before it became an agent

    def exec_then_setsid(self, init_listed=True, reaper=False, restart=False, empty_first=False, **recheck):
        # codex 2 leads session 2; its shell 4 runs 3 (session 2); the shell exits; between two samples 3 execs
        # claude, leaves 8 in session 2 through a short-lived child, and calls setsid() into session 3. reaper: a
        # subreaper 50 (systemd --user, own session) adopts the orphans instead of init; restart: the service
        # restarts between those two samples
        init = [group(proc(1, 0, start=0), 1, 1)] if init_listed else []
        up = 1
        if reaper:
            init.append(group(proc(50, 1, start=500), 50, 50))
            up = 50
        codex = group(proc(2, up, comm="codex", agent=True, start=1000), 2, 2)
        self.t.update(snap(*init, codex, group(proc(4, 2, start=1004), 4, 2), group(proc(3, 4, start=1006), 3, 2)))
        self.t.update(snap(*init, codex, group(proc(3, up, start=1006), 3, 2)))
        if restart:  # "crash": nothing but the history is kept; "stop": the last listing is saved too
            old, self.t = self.t, Tracker()
            self.t.restore(old.export(), **({"listed": old.listing()} if restart == "stop" else {}))
        if empty_first:  # the first sample after the start lists no process
            self.t.update(snap())
        now_claude = group(proc(3, up, comm="claude", agent=True, start=1006), 3, 3)
        left = lambda w: group(proc(8, up, w, start=1013), 8, 2)
        self.t.update(snap(*init, codex, now_claude, left(1 * MB)), **recheck)
        return self.t.update(snap(*init, codex, now_claude, left(2001 * MB)))

    def test_id_an_agent_left_after_its_exec_is_one_it_has_been_in(self):
        out = self.exec_then_setsid()
        self.assertEqual(sum(d.total for d in out.values()), 0)

    def test_id_an_agent_left_after_its_exec_without_init_listed(self):
        out = self.exec_then_setsid(init_listed=False)
        self.assertEqual(sum(d.total for d in out.values()), 0)

    def test_agent_that_stays_in_its_id_after_its_exec_keeps_its_orphans(self):
        # shell 170 (session 170) execs codex and stays; codex's later detached job joins it
        self.t.update(snap(group(proc(170, 1), 170, 170)))
        codex = group(proc(170, 1, comm="codex", agent=True), 170, 170)
        self.t.update(snap(codex))
        self.t.update(snap(codex, group(proc(190, 1, 1 * MB), 190, 170)))
        out = self.t.update(snap(codex, group(proc(190, 1, 6 * MB), 190, 170)))
        self.assertEqual(out[("codex", 170, 1700)].children_bytes, 5 * MB)

    def test_id_left_after_an_exec_is_forgotten_when_it_ends(self):
        # as above, then session 2 ends; pid 2 later leads claude 100's new shell, whose detached job joins claude
        self.exec_then_setsid()
        now_claude = group(proc(3, 1, comm="claude", agent=True, start=1006), 3, 3)
        lead = group(proc(100, 1, comm="claude", agent=True, start=1000), 100, 100)
        init = group(proc(1, 0, start=0), 1, 1)
        self.t.update(snap(init, now_claude, lead))
        self.t.update(snap(init, now_claude, lead, group(proc(2, 100, start=9000), 2, 2)))
        job = lambda w: group(proc(210, 1, w, start=9100), 210, 2)
        self.t.update(snap(init, now_claude, lead, job(1 * MB)))
        out = self.t.update(snap(init, now_claude, lead, job(6 * MB)))
        self.assertEqual(out[("claude", 100, 1000)].children_bytes, 5 * MB)

    def test_agent_first_seen_as_an_agent_still_takes_its_parents_id(self):
        # claude's shell 200 (session 200) starts codex 300, which calls setsid() before any sample; its job 310
        # left in session 200 joins nobody
        shell = group(proc(200, 100), 200, 200)
        self.t.update(snap(claude(), shell))
        codex = group(proc(300, 200, comm="codex", agent=True), 300, 300)
        self.t.update(snap(claude(), shell, codex, group(proc(310, 1, 1 * MB), 310, 200)))
        out = self.t.update(snap(claude(), shell, codex, group(proc(310, 1, 2001 * MB), 310, 200)))
        self.assertEqual(out[self.claude].children_bytes, 0)


    # AIM-7: reuse checks limited to the listing, a parent that only moved session, the parent-follow rule, gaps

    def test_child_of_a_parent_handed_out_before_the_listing_joins_in_that_sample(self):
        # 5000 started between the samples, before the listing began, and exits right after it: pid 5000 was not
        # handed out during the listing, so the listed 5000 is 5150's parent
        out2, out3 = self.member_with_new_child(100, gone=True, new_pids=(4990, 5200), listing=(5100, 5200))
        self.assertEqual((out2[self.claude].children_bytes, out3[self.claude].children_bytes), (1 * MB, 2000 * MB))

    def test_child_of_a_parent_pid_reused_during_the_listing_does_not_join_the_old_member(self):
        out2, out3 = self.member_with_new_child(5000, gone=True, new_pids=(4990, 5200), listing=(4990, 5200))
        self.assertEqual((total(out2, self.claude), total(out3, self.claude)), (0, 0))

    def test_every_parent_is_in_doubt_when_the_counter_is_unknown_after_the_listing(self):
        out2, _ = self.member_with_new_child(100, gone=True, new_pids=(4990, None), listing=(5100, None))
        self.assertEqual(out2[self.claude].children_bytes, 0)

    def test_leader_handed_out_before_the_listing_leads_its_id_when_gone_at_the_recheck(self):
        # the shell 5000 and its job are gone at the re-check, but pid 5000 was not handed out during the listing
        out = self.new_shell_with_a_job(50010, lambda lead, job: alive(lead), listing=(5050, 5100))
        self.assertEqual(out[self.claude].children_bytes, 3 * MB)

    def test_leader_gone_at_the_recheck_with_its_pid_handed_out_during_the_listing_does_not_lead(self):
        out = self.new_shell_with_a_job(50010, lambda lead, job: alive(lead), listing=(4990, 5100))
        self.assertEqual(out[self.claude].children_bytes, 0)

    def test_id_reused_between_the_samples_before_the_listing_loses_its_leader(self):
        # claude's shell 5000 and its job 5001 exit between the samples; session 5000 ends and pid 5000 is handed
        # out again before the listing begins; the stranger 5100 is listed in the new session 5000
        self.t.update(snap(claude(), group(proc(5000, 100), 5000, 5000), group(proc(5001, 5000), 5001, 5000)))
        gone = lambda pid, start, sid: False
        stranger = lambda w: group(proc(5100, 1, w, start=90000), 5100, 5000)
        self.t.update(snap(claude(), stranger(1 * MB)), new_pids=(4990, 5200), still_holds=gone,
                      listing=(5150, 5200))
        out = self.t.update(snap(claude(), stranger(2001 * MB)), new_pids=(5200, 5300), still_holds=gone,
                            listing=(5250, 5300))
        self.assertEqual(total(out, self.claude), 0)

    def test_new_child_of_a_parent_that_moved_session_by_the_recheck_joins(self):
        # 5000 calls setsid() between the listing and the re-check: still alive with the same start, still the parent
        out2, out3 = self.member_with_new_child(100, gone=False, new_pids=(4990, 5200), moved=True)
        self.assertEqual((out2[self.claude].children_bytes, out3[self.claude].children_bytes), (1 * MB, 2000 * MB))

    def test_holder_that_left_the_id_by_the_recheck_does_not_keep_it(self):
        # the job 5001 called setsid() by the re-check: it no longer proves that session 5000 was not freed
        out = self.new_shell_with_a_job(50010, lambda lead, job: alive(lead, group(job, 5001, 5001)))
        self.assertEqual(out[self.claude].children_bytes, 0)

    def test_child_of_a_process_unsure_of_its_parent_joins_through_the_id(self):
        # claude's member 5000 exits right after the listing; its new child 5150 waits a sample, but the grandchild
        # 5160 is in claude's own unmixed session id 100: it joins through it, as any process there
        lead, member = self.lead(), group(proc(5000, 100, start=50000), 5000, 100)
        self.t.update(snap(lead, member))
        child = group(proc(5150, 5000, start=96010), 5150, 100)
        grandchild = group(proc(5160, 5150, 1 * MB, start=96020), 5160, 100)
        out = self.t.update(snap(lead, member, child, grandchild), new_pids=(4990, 5200),
                            still_holds=alive(lead, child, grandchild), listed_at=95000)
        self.assertEqual(out[self.claude].children_bytes, 1 * MB)

    def unsure_child_in_an_id_its_leader_left(self):
        # claude's shell 7 led session 7 and has exited; codex 190 (own session) forks 200 in session 7 and exits
        # right after the listing; an orphan 201 sits in session 7 too
        init = group(proc(1, 0, start=0), 1, 1)
        self.t.update(snap(init, claude(), group(proc(7, 100, start=1001), 7, 7)))
        codex = group(proc(190, 1, comm="codex", agent=True, start=1018), 190, 190)
        orphan = lambda w: group(proc(201, 1, w, start=1019), 201, 7)
        child = lambda ppid=190: group(proc(200, ppid, start=1018), 200, 7)
        self.t.update(snap(init, claude(), codex, child(), orphan(1 * MB)), new_pids=(110, 220),
                      still_holds=alive(init, claude(), child(), orphan(0)), listed_at=1022)
        return init, child, orphan

    def test_child_unsure_of_its_parent_closes_the_id_its_leader_left(self):
        init, child, orphan = self.unsure_child_in_an_id_its_leader_left()
        out = self.t.update(snap(init, claude(), child(1), orphan(2001 * MB)), new_pids=(220, 230),
                            still_holds=alive(init, claude(), child(1), orphan(0)), listed_at=7022)
        self.assertEqual(total(out, self.claude), 0)

    def test_the_unsure_childs_mark_survives_a_restart(self):
        self.unsure_child_in_an_id_its_leader_left()
        restarted = Tracker()
        restarted.restore(self.t.export())
        self.assertIn(7, restarted.mixed)

    def test_new_child_listed_with_a_parent_that_started_after_it_does_not_join(self):
        # the counter cannot be read: a stranger's child 4000 is new; its parent exited and pid 5000 went to
        # claude's new member, which started after 4000
        lead = self.lead()
        self.t.update(snap(lead))
        mine = group(proc(5000, 100, start=95003), 5000, 100)
        stranger_child = lambda w: group(proc(4000, 5000, w, start=90000), 4000, 4000)
        self.t.update(snap(lead, mine, stranger_child(1 * MB)))
        out = self.t.update(snap(lead, mine, stranger_child(2001 * MB)))
        self.assertEqual(total(out, self.claude), 0)


    def test_listing_range_applies_at_the_first_sample(self):
        # no earlier sample, so no range since it; pid 5000 was handed out during this first listing and is gone
        # at the re-check: 5150, which called setsid(), may be a stranger's and is never counted
        lead, member = self.lead(), group(proc(5000, 100, start=50000), 5000, 100)
        child = lambda w, ppid=5000: group(proc(5150, ppid, w, start=96010), 5150, 5150)
        self.t.update(snap(lead, member, child(1 * MB)), still_holds=alive(lead, child(0)), listed_at=95000,
                      listing=(4990, 5200))
        out = self.t.update(snap(lead, child(2001 * MB, 1)), new_pids=(5200, 5300),
                            still_holds=alive(lead, child(0, 1)), listed_at=101000, listing=(5250, 5300))
        self.assertEqual(total(out, self.claude), 0)

    # AIM-8: a reused previous id, subreapers, the AIM-6 branches pinned

    def test_previous_id_that_ended_and_was_reused_marks_nothing(self):
        # terminal shell 50 runs 3; between two samples 3 execs codex and calls setsid(), session 50 ends, and pid 50
        # leads claude's new shell; claude's detached job 51 there joins claude
        init = group(proc(1, 0, start=0), 1, 1)
        self.t.update(snap(init, claude(), group(proc(50, 1, start=500), 50, 50), group(proc(3, 50, start=600), 3, 50)))
        codex = group(proc(3, 1, comm="codex", agent=True, start=600), 3, 3)
        shell = group(proc(50, 100, start=9000), 50, 50)
        self.t.update(snap(init, claude(), codex, shell), new_pids=(40, 60),
                      still_holds=alive(init, claude(), codex, shell))
        job = lambda w: group(proc(51, 1, w, start=9100), 51, 50)
        self.t.update(snap(init, claude(), codex, job(1 * MB)), new_pids=(60, 61))
        out = self.t.update(snap(init, claude(), codex, job(6 * MB)), new_pids=(61, 62))
        self.assertEqual(out[self.claude].children_bytes, 5 * MB)

    def test_previous_id_held_through_the_listing_is_marked_inside_the_pid_range(self):
        # the AIM-6 example with pid 2 handed out since the last sample: codex 2 held session 2 at both samples
        # and still holds it after the listing, so the id was not reused
        codex = group(proc(2, 1, comm="codex", agent=True, start=1000), 2, 2)
        out = self.exec_then_setsid(new_pids=(1, 20), still_holds=alive(codex))
        self.assertEqual(sum(d.total for d in out.values()), 0)

    def test_previous_id_whose_leader_is_unreadable_at_the_recheck_stays_marked(self):
        # code review 1, MAJOR: codex's shell 50 leads session 50 holding 3; between two samples 3 execs claude, leaves
        # 8 in session 50 and calls setsid(); pid 50 is in the range and the shell cannot be read at the re-check
        init = group(proc(1, 0, start=0), 1, 1)
        codex = group(proc(2, 1, comm="codex", agent=True, start=1000), 2, 2)
        shell = group(proc(50, 2, start=1001), 50, 50)
        self.t.update(snap(init, codex, shell, group(proc(3, 50, start=1006), 3, 50)))
        now_claude = group(proc(3, 1, comm="claude", agent=True, start=1006), 3, 3)
        left = lambda w: group(proc(8, 1, w, start=1013), 8, 50)
        self.t.update(snap(init, codex, shell, now_claude, left(1 * MB)), new_pids=(40, 60),
                      still_holds=alive(init, codex, now_claude, left(0)), listing=(40, 60))
        out = self.t.update(snap(init, codex, shell, now_claude, left(2001 * MB)), new_pids=(60, 61),
                            still_holds=alive(init, codex, shell, now_claude, left(0)))
        self.assertEqual(sum(d.total for d in out.values()), 0)

    def previous_listing_missed_the_leader(self, shell_start):
        # code review 2: during the first listing codex's shell 50 forks, calls setsid() and forks 3; only 3 is listed.
        # By the next sample 3 has exec'd claude, left 8 in session 50 and called setsid(); the shell is listed now, not
        # new: it started before 3, or in the same clock tick
        init = group(proc(1, 0, start=0), 1, 1)
        codex = group(proc(2, 1, comm="codex", agent=True, start=1000), 2, 2)
        shell = group(proc(50, 2, start=shell_start), 50, 50)
        self.t.update(snap(init, codex, group(proc(3, 50, start=1006), 3, 50)))
        now_claude = group(proc(3, 1, comm="claude", agent=True, start=1006), 3, 3)
        left = lambda w: group(proc(8, 1, w, start=1013), 8, 50)
        self.t.update(snap(init, codex, shell, now_claude, left(1 * MB)))
        return self.t.update(snap(init, codex, shell, now_claude, left(2001 * MB)))

    def test_previous_id_whose_leader_the_previous_listing_missed_stays_marked(self):
        out = self.previous_listing_missed_the_leader(1001)
        self.assertEqual(sum(d.total for d in out.values()), 0)

    def test_previous_id_whose_missed_leader_started_in_the_same_tick_stays_marked(self):
        out = self.previous_listing_missed_the_leader(1006)
        self.assertEqual(sum(d.total for d in out.values()), 0)

    def test_previous_id_whose_leader_has_exited_stays_marked(self):
        # codex's shell 50 (session 50) exits, leaving 51 and 3 there; 3 then execs claude, leaves 8 in session 50 and
        # calls setsid(): no process has pid 50, so nothing shows the session ended
        init = group(proc(1, 0, start=0), 1, 1)
        codex = group(proc(2, 1, comm="codex", agent=True, start=1000), 2, 2)
        job = group(proc(51, 1, start=1002), 51, 50)
        self.t.update(snap(init, codex, group(proc(50, 2, start=1001), 50, 50), group(proc(51, 50, start=1002), 51, 50),
                           group(proc(3, 50, start=1006), 3, 50)))
        self.t.update(snap(init, codex, job, group(proc(3, 1, start=1006), 3, 50)))
        now_claude = group(proc(3, 1, comm="claude", agent=True, start=1006), 3, 3)
        left = lambda w: group(proc(8, 1, w, start=1013), 8, 50)
        self.t.update(snap(init, codex, job, now_claude, left(1 * MB)))
        out = self.t.update(snap(init, codex, job, now_claude, left(2001 * MB)))
        self.assertEqual(sum(d.total for d in out.values()), 0)

    def test_id_an_agent_left_after_its_exec_under_a_subreaper(self):
        # the AIM-6 example with the orphans adopted by a subreaper instead of init
        out = self.exec_then_setsid(reaper=True)
        self.assertEqual(sum(d.total for d in out.values()), 0)

    def test_parents_id_is_not_marked_for_a_process_seen_before_its_exec(self):
        # claude's shell 40 (session 40) started 3, which called setsid() before the first sample; 3 then execs codex
        # and stays in session 3: session 40 holds only claude's processes, and claude's job 41 there counts
        init, sh = group(proc(1, 0, start=0), 1, 1), group(proc(40, 100, start=1040), 40, 40)
        self.t.update(snap(init, claude(), sh, group(proc(3, 40, start=1050), 3, 3)))
        codex = group(proc(3, 40, comm="codex", agent=True, start=1050), 3, 3)
        self.t.update(snap(init, claude(), sh, codex))
        job = lambda w: group(proc(41, 1, w, start=1060), 41, 40)
        self.t.update(snap(init, claude(), sh, codex, job(1 * MB)))
        out = self.t.update(snap(init, claude(), sh, codex, job(6 * MB)))
        self.assertEqual(out[self.claude].children_bytes, 5 * MB)

    def test_agent_that_execs_another_agent_and_moves_marks_its_earlier_id_for_the_new_agent(self):
        # claude's shell 2 (session 2) runs codex 3 there; the shell exits; codex execs claude and calls setsid(). The
        # saved history is what this changes: codex's own membership already marks session 2, so no byte count can
        # tell the two apart here
        init = group(proc(1, 0, start=0), 1, 1)
        self.t.update(snap(init, claude(), group(proc(2, 100, start=1002), 2, 2),
                           group(proc(3, 2, comm="codex", agent=True, start=1006), 3, 2)))
        self.t.update(snap(init, claude(), group(proc(3, 1, comm="codex", agent=True, start=1006), 3, 2),
                           group(proc(9, 1, start=1009), 9, 2)))
        self.t.update(snap(init, claude(), group(proc(3, 1, comm="claude", agent=True, start=1006), 3, 3),
                           group(proc(9, 1, start=1009), 9, 2)))
        self.assertIn(("claude", 3, 1006), self.t.export()[2])

    def test_crash_between_the_two_samples_forgets_the_earlier_id(self):
        # an accepted limit (AIM-8, AIM-10): after a crash claude 3 counts as first seen, so its id is its parent's
        # (init's), and 8, which it left in codex's session 2, is counted for codex
        out = self.exec_then_setsid(restart="crash")
        self.assertEqual((out[("codex", 2, 1000)].children_bytes, out[("claude", 3, 1006)].total), (2000 * MB, 0))

    # AIM-10: the last listing saved at a clean stop

    def test_clean_stop_between_the_two_samples_keeps_the_earlier_id(self):
        out = self.exec_then_setsid(restart="stop")
        self.assertEqual(sum(d.total for d in out.values()), 0)

    def test_empty_first_sample_after_a_stop_uses_no_saved_listing(self):
        # AIM-11: the saved listing stands in for the first update only, also when that one lists nothing: at the
        # second, the earlier sample is the empty one, so the result is the crash case
        out = self.exec_then_setsid(restart="stop", empty_first=True)
        self.assertEqual((out[("codex", 2, 1000)].children_bytes, out[("claude", 3, 1006)].total), (2000 * MB, 0))

    def test_saved_listing_is_released_after_the_first_update(self):
        t = Tracker()
        t.restore({}, [[2, 1000, 2], [3, 1006, 2]])
        t.update(snap())
        self.assertEqual((t._listed, t.listing()), ({}, []))

    def test_listing_is_the_last_snapshot_or_the_one_still_pending(self):
        self.t.update(snap(claude(), group(proc(200, 100), 200, 200)))
        self.assertEqual(self.t.listing(), [[100, 1000, 0], [200, 2000, 200]])
        fresh = Tracker()
        fresh.restore({}, listed=[[7, 70, 7]])
        self.assertEqual(fresh.listing(), [[7, 70, 7]])  # stopped again before any sample: kept as it was
        fresh.update(snap(claude()))
        self.assertEqual(fresh.listing(), [[100, 1000, 0]])

    def test_saved_listing_stands_in_only_for_the_first_update(self):
        # 3 was listed in session 2 before the stop; it is not listed at the first sample after the start, then
        # shows as claude in session 3: the saved listing is gone by then, so 3 counts as first seen
        self.t.restore({}, listed=[[3, 1006, 2]])
        init = group(proc(1, 0, start=0), 1, 1)
        codex = group(proc(2, 1, comm="codex", agent=True, start=1000), 2, 2)
        self.t.update(snap(init, codex))
        self.t.update(snap(init, codex, group(proc(3, 1, comm="claude", agent=True, start=1006), 3, 3)))
        self.assertEqual(self.t.born[("claude", 3, 1006)], 1)

    def test_saved_listing_counts_no_bytes(self):
        self.t.restore({}, listed=[[100, 1000, 0]])
        self.assertEqual(self.t.update(snap(claude(5 * MB))), {})

    def test_number_reused_while_stopped_is_not_marked(self):
        # terminal shell 50 runs 3; the service stops; 3 execs codex and calls setsid(), session 50 ends and pid 50
        # leads claude's new shell; the service starts: claude's detached job 51 there joins claude
        init = group(proc(1, 0, start=0), 1, 1)
        self.t.restore({}, listed=[[1, 0, 1], [100, 1000, 0], [50, 500, 50], [3, 600, 50]])
        codex = group(proc(3, 1, comm="codex", agent=True, start=600), 3, 3)
        shell = group(proc(50, 100, start=9000), 50, 50)
        self.t.update(snap(init, claude(), codex, shell))
        job = lambda w: group(proc(51, 1, w, start=9100), 51, 50)
        self.t.update(snap(init, claude(), codex, shell, job(1 * MB)))
        out = self.t.update(snap(init, claude(), codex, shell, job(6 * MB)))
        self.assertEqual(out[self.claude].children_bytes, 5 * MB)

def alive(*procs):
    """A re-check that finds exactly these processes, each in its listed session id (sid None: in any)."""
    held = {(p.pid, p.start, p.sid) for p in procs}
    return lambda pid, start, sid: (pid, start, sid) in held or sid is None and any(
        (pid, start) == h[:2] for h in held)


if __name__ == "__main__":
    unittest.main()
