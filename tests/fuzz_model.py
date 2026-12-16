"""Fuzz model of session attribution (AIM-5 to AIM-11): a small Linux-like process world sampled by the Tracker.

The world has pid reuse (pid_max 120; a pid still used as a session id is never handed out), sessions and
setsid(), forks, exits (children go to the nearest subreaper, which odd seeds have, else to init), agents
started as agents and processes that exec into one, and processes that fork, exit or call setsid() while a listing
runs (pids are listed in order, as /proc is read).
Every seed divisible by 3 restarts the service cleanly once (AIM-11): a new Tracker restored from the history
and the last listing, as at a SIGTERM.
Each sample reads the pid counter before and after the listing, re-checks after it, and passes the tick the
listing began and the pids handed out during it. For each listed process the model knows the agent session it
truly belongs to.

It counts the process-samples the Tracker credits to an agent session that is not theirs ("wrong"), and those
that belong to one but are counted for none ("uncounted"), out of all that belong to one ("owned").

Accepted limits, where any credit counts as right (each is an accepted limit of the Tracker, in README Limits or the
AIM-1 to AIM-11 intents):
- an agent that lived less than one sample: whatever it left is unknowable;
- an agent first seen already as an agent: every session id that it, or a process under it, leads starts with it, with
  what their processes started (AIM-4 for its own id; AIM-8 for the ids of the processes under it);
- a process under one that execs into an agent counts for the new agent too, as its child;
- no exec happens while a listing runs (an exec racing the listing is an older, separate limit).
- the service forgets takeovers on a restart (README Limits): after a restart a live agent that took over a listed
  process, and one exec'd before the new service's first listing, counts as first seen as an agent (AIM-11).

usage: python3 tests/fuzz_model.py [--repo DIR] SEEDS [FIRST]
"""
import argparse
import inspect
import random
import sys

PID_MAX = 120
AGENTS = ("claude", "codex")


class World:
    def __init__(self, rng, proc_cls=None, reaper=False):
        if proc_cls is None:
            from agent_io_monitor.procfs import Proc as proc_cls
        self.proc_cls = proc_cls
        self.rng = rng
        self.tick = 1000
        self.last = 1
        self.procs = {}  # pid -> dict(pid, ppid, start, sid, agent, owner)
        self.captured = set()  # (pid, start) of every process some listing saw
        self.takeovers = set()  # (pid, start) of every process that exec'd into an agent after a listing saw it
        self.procs[1] = dict(pid=1, ppid=0, start=0, sid=1, agent=None, owner=None, ok={None})
        self.reaper = None  # a subreaper (systemd --user): terminal shells start under it, it adopts their orphans
        if reaper:
            self.reaper = self.fork(1)
            self.setsid(self.reaper)

    def step_tick(self):
        if self.rng.random() < 0.6:
            self.tick += 1

    def free(self, pid):
        return pid not in self.procs and all(p["sid"] != pid for p in self.procs.values())

    def alloc(self):
        for _ in range(PID_MAX):
            self.last = self.last + 1 if self.last < PID_MAX else 2
            if self.free(self.last):
                return self.last
        return None

    def fork(self, parent, agent=None):
        pid = self.alloc()
        if pid is None:
            return None
        par = self.procs[parent]
        owner = par["owner"] if par["agent"] is None else (par["agent"], par["pid"], par["start"])
        p = dict(pid=pid, ppid=parent, start=self.tick, sid=par["sid"], agent=None, owner=owner,
                 ok={owner} if par["agent"] is not None else set(par["ok"]))
        self.procs[pid] = p
        if agent:
            self.exec_agent(pid, agent)
        return pid

    def exec_agent(self, pid, agent):
        p = self.procs[pid]
        p["agent"] = agent
        p["owner"] = (agent, p["pid"], p["start"])
        p["ok"] = {p["owner"]}
        if (pid, p["start"]) in self.captured:
            self.takeovers.add((pid, p["start"]))  # a listed process took over: the service forgets it on a restart
        else:
            # accepted (AIM-4, AIM-8): an agent first seen already as an agent takes with it the whole session ids
            # that it and the non-agent processes under it lead
            under, todo = {pid}, [pid]
            while todo:
                x = todo.pop()
                for q in self.procs.values():
                    if q["ppid"] == x and q["agent"] is None and q["pid"] not in under:
                        under.add(q["pid"])
                        todo.append(q["pid"])
            led = {x for x in under if self.procs[x]["sid"] == x}
            todo = [q["pid"] for q in self.procs.values() if q["sid"] in led and q["agent"] is None]
            while todo:  # and, as their children, what they started
                x = self.procs[todo.pop()]
                if p["owner"] not in x["ok"]:
                    x["ok"].add(p["owner"])
                    todo += [q["pid"] for q in self.procs.values() if q["ppid"] == x["pid"] and q["agent"] is None]
        # accepted (AIM-4 README): a process still under the exec'ing one counts for the new agent, as its child
        todo = [pid]
        while todo:
            x = todo.pop()
            for q in self.procs.values():
                if q["ppid"] == x and q["agent"] is None:
                    q["ok"].add(p["owner"])
                    todo.append(q["pid"])

    def forget_takeovers(self):
        """At a restart (AIM-11): the new service knows no takeover, so a live agent whose process some listing saw
        before its exec counts as first seen as an agent, and so does a process that execs into one before the new
        service has listed it. An agent started as one gains nothing."""
        self.captured.clear()
        for pid, p in list(self.procs.items()):
            if p["agent"] is not None and (pid, p["start"]) in self.takeovers:
                self.exec_agent(pid, p["agent"])

    def setsid(self, pid):
        p = self.procs[pid]
        if p["sid"] != pid and all(q["sid"] != pid for q in self.procs.values()):
            p["sid"] = pid

    def exit(self, pid):
        """Its children go to the nearest subreaper above it, else to init, as on Linux."""
        up = self.procs[pid]["ppid"]
        while up not in (0, 1, self.reaper):
            up = self.procs[up]["ppid"]
        del self.procs[pid]
        for q in self.procs.values():
            if q["ppid"] == pid:
                q["ppid"] = up if up == self.reaper else 1

    def event(self, listing=False):
        rng, live = self.rng, [p for p in self.procs if p not in (1, self.reaper)]
        r = rng.random()
        if listing and 0.40 <= r < 0.66:
            r = 0.30  # no exec while listing: an exec racing the listing is a separate, older limit
        if not live or r < 0.05:
            sh = self.fork(self.reaper or 1)  # a new terminal shell
            if sh:
                self.setsid(sh)
        elif r < 0.40:
            self.fork(rng.choice(live))
        elif r < 0.48:
            self.fork(rng.choice(live), agent=rng.choice(AGENTS))
        elif r < 0.60:
            self.setsid(rng.choice(live))
        elif r < 0.66:
            pid = rng.choice(live)
            if self.procs[pid]["agent"] is None or rng.random() < 0.3:
                self.exec_agent(pid, rng.choice(AGENTS))
        elif len(live) > 4:
            self.exit(rng.choice(live))
        self.step_tick()

    def capture(self, p):
        return self.proc_cls(pid=p["pid"], ppid=p["ppid"], start=p["start"], comm=p["agent"] or "sh", cwd="/w",
                    agent=p["agent"], threads=((p["pid"], 0),), pgid=p["sid"], sid=p["sid"]), (p["owner"], set(p["ok"]))

    def listing(self, mid_rate):
        snap, truth = {}, {}
        for pid in range(1, PID_MAX + 1):
            if self.rng.random() < mid_rate:
                self.event(listing=True)
            p = self.procs.get(pid)
            if p is not None:
                proc, owner = self.capture(p)
                self.captured.add((proc.pid, proc.start))
                snap[(proc.pid, proc.start)] = proc
                truth[(proc.pid, proc.start)] = owner
        for (pid, start), (owner, ok) in truth.items():  # an exec later in the same listing: its rule applies too
            p = self.procs.get(pid)
            if p is not None and p["start"] == start:
                ok |= p["ok"]
        return snap, truth

    def still_holds(self, pid, start, sid):
        """As procfs.still_holds: sid None checks the start time only."""
        p = self.procs.get(pid)
        return p is not None and p["start"] == start and sid in (None, p["sid"])


def run(seed, samples=25, tracker_cls=None, proc_cls=None):
    """(wrong, uncounted, owned) process-samples for one seed."""
    if tracker_cls is None:
        from agent_io_monitor.attribution import Tracker as tracker_cls
    rng = random.Random(seed)
    w = World(rng, proc_cls, reaper=seed % 2 == 1)  # even seeds draw the same worlds as before AIM-8
    t = tracker_cls()
    restart = restart_at(seed, samples)
    params = inspect.signature(t.update).parameters
    takes_tick, takes_listing = "listed_at" in params, "listing" in params
    for _ in range(rng.randrange(3, 12)):
        w.event()
    wrong = uncounted = owned = 0
    mark = None
    seen_agents = set()
    for i in range(samples):
        if i == restart and hasattr(t, "listing"):  # a clean stop and start (AIM-10): history and last listing kept
            old, t = t, tracker_cls()
            t.restore(old.export(), old.listing())
            mark = None  # the new service has no pid mark yet
            w.forget_takeovers()
        for _ in range(rng.randrange(0, 12)):
            w.event()
        before, listed_at = w.last, w.tick
        snap, truth = w.listing(rng.choice((0.0, 0.02, 0.08)))
        after = w.last
        new_pids = (mark, after) if mark is not None else None
        kw = {"listed_at": listed_at} if takes_tick else {}
        if takes_listing:
            kw["listing"] = (before, after)
        t.update(snap, new_pids, w.still_holds, **kw)
        mark = before
        seen_agents |= {(p.agent, p.pid, p.start) for p in snap.values() if p.agent}
        for k, (owner, ok) in truth.items():
            got = t.members.get(k)
            if owner is not None and owner not in seen_agents:
                continue  # its agent lived less than a sample: unknowable (accepted in AIM-1)
            owned += owner is not None
            if got is not None and got not in ok:
                wrong += 1
            elif got is None and owner is not None:
                uncounted += 1
    return wrong, uncounted, owned


def restart_at(seed, samples=25):
    """The sample before which the service restarts cleanly (AIM-11), or None: every seed divisible by 3, at a
    point drawn from its own generator so the world's draws stay as before."""
    return random.Random(seed * 7919 + 1).randrange(1, samples) if seed % 3 == 0 else None


def totals(seeds, **kw):
    """(wrong, uncounted, owned, seeds with a wrong credit) over the given seeds."""
    w = u = o = 0
    bad = []
    for seed in seeds:
        wr, un, ow = run(seed, **kw)
        w, u, o = w + wr, u + un, o + ow
        if wr:
            bad.append(seed)
    return w, u, o, bad


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="fuzz model of session attribution")
    ap.add_argument("--repo", help="measure the Tracker of another checkout")
    ap.add_argument("seeds", type=int)
    ap.add_argument("first", type=int, nargs="?", default=0)
    a = ap.parse_args(argv)
    from pathlib import Path
    sys.path.insert(0, a.repo or str(Path(__file__).resolve().parent.parent))
    from agent_io_monitor.attribution import Tracker
    from agent_io_monitor.procfs import Proc
    w, u, o, bad = totals(range(a.first, a.first + a.seeds), tracker_cls=Tracker, proc_cls=Proc)
    print(f"seeds {a.seeds}: wrong {w} process-samples in {len(bad)} seeds (first {bad[:5]}), "
          f"uncounted {u} of {o} owned ({100 * u / max(o, 1):.1f}%)")


if __name__ == "__main__":
    main()
