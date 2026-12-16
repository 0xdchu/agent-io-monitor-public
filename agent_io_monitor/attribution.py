"""Turn successive process snapshots into bytes written per agent session.

A session is one agent process plus every process started under it. Membership is sticky: a process
that detaches (reparents to init) stays in its session until it exits.

Bytes come only from per-thread counters. Each thread is counted from its last seen value (or from 0
when first seen), so a byte is never counted twice. What a thread writes after its last sample, and
threads or processes that live less than one sample, are not counted (owner decision 2026-12-15:
an undercount of short-lived work over any risk of a phantom burst).
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace

from agent_io_monitor.procfs import Proc

PKey = tuple[int, int]  # (pid, start)
SKey = tuple[str, int, int]  # (agent, pid, start)


@dataclass(frozen=True)
class Delta:
    self_bytes: int
    children_bytes: int

    @property
    def total(self) -> int:
        return self.self_bytes + self.children_bytes


@dataclass
class SessionInfo:
    agent: str
    pid: int
    cwd: str
    member_pids: list[int] = field(default_factory=list)


def thread_growth(p: Proc, before: Proc | None) -> int:
    """Bytes p's readable threads wrote since `before` (the same process at the last sample, or None).

    A thread first seen in a process that is itself new counts from 0. A thread that was hidden (None)
    at the last sample, and every thread of a process that exec'd since (a non-main thread that execs
    takes over the main thread's id with its own counter), only sets a baseline: no phantom burst.
    """
    if before is None:
        return sum(w for _, w in p.threads if w is not None)
    if p.image and before.image and p.image != before.image:
        return 0
    old = dict(before.threads)
    total = 0
    for tid, w in p.threads:
        if w is None:
            continue
        if tid not in old:
            total += w  # a thread started since the last sample
        elif old[tid] is not None:
            total += max(0, w - old[tid])
    return total


def carry_hidden(p: Proc, before: Proc | None) -> Proc:
    """A thread whose counter is hidden now keeps its last seen value, so it is not counted from 0 again
    when it shows; a thread never seen readable stays None. A masked image keeps the last seen one, so an
    exec into a program that is hidden for a while is still noticed when it shows."""
    if before is None:
        return p
    if not p.image and before.image:
        p = replace(p, image=before.image)
    if all(w is not None for _, w in p.threads):
        return p
    old = dict(before.threads)
    return replace(p, threads=tuple((tid, old.get(tid) if w is None else w) for tid, w in p.threads))


def _handed_out(pid: int, new_pids: tuple[int, int] | None) -> bool:
    """Whether pid lies in the cyclic range after < pid <= upto (it wraps past pid_max when upto < after)."""
    if new_pids is None:
        return False
    after, upto = new_pids
    if upto is None:
        return True
    return after < pid <= upto if after <= upto else (pid > after or pid <= upto)


class Tracker:
    def __init__(self) -> None:
        self.prev: dict[PKey, Proc] | None = None
        self.members: dict[PKey, SKey] = {}
        self.info: dict[SKey, SessionInfo] = {}
        self.led: dict[int, SKey] = {}  # session id -> the session whose member leads it
        self.seen: dict[int, set[SKey]] = {}  # session id -> the agent sessions that have been in it
        self.mixed: set[int] = set()  # session ids that have held processes of more than one agent session
        self._by_pid: dict[int, PKey] = {}  # pid -> process in the snapshot being assigned
        self._alive: set[int] = set()  # session ids in the snapshot being assigned
        self.n = 0  # updates so far
        self.first_seen: dict[PKey, int] = {}  # process -> the update it was first seen in
        self.took_over: dict[PKey, int] = {}  # session root seen as a non-agent or another agent, then as this one
        self._listing: tuple[int, int | None] | None = None  # pids handed out during this update's listing
        self._still_holds = None  # still_holds of the update being assigned
        self._snap: dict[PKey, Proc] = {}  # the snapshot being assigned
        self._gone: dict[int, bool] = {}  # ids in the range whose leader no listed holder vouches for, this update
        self._here: dict[PKey, bool] = {}  # listed parents in the range the re-check still finds, this update
        self._listed_at: int | None = None  # the clock tick under way when the listing of this update began
        self._in_sid: dict[int, list] = {}  # session id -> the processes listed in it, this update
        self._unsure: set[PKey] = set()  # new processes whose listed parent may not be theirs: no join this update
        # agent session -> the session id it started in (its parent's, or its own process's before the exec), read when
        # the session is first seen. It only matters in that update: _note_mixed then adds the agent to that id's
        # history (seen), which keeps it for as long as the id lives. Reading it again later, keeping it when unset or
        # dropping it once the id ends only ever yields an id the agent is in already, or nothing (AIM-9: three such
        # mutants give the same fuzz numbers as this code)
        self.born: dict[SKey, int | None] = {}
        self._listed: dict[PKey, int] = {}  # the listing saved at the last clean stop, until the first update

    def restore(self, seen: dict[int, set[SKey]], listed=None) -> None:
        """Take back what each session id had held before a restart (same boot), and the last listing saved at a
        clean stop ([pid, start, sid] each): the first update uses it as the earlier sample, for the id a process
        was in before it became an agent only."""
        self.seen = {sid: set(o) for sid, o in seen.items() if o}
        self.mixed = {sid for sid, o in self.seen.items() if len(o) > 1}
        self._listed = {(pid, start): sid for pid, start, sid in listed or ()}

    def listing(self) -> list[list[int]]:
        """The last listing as [pid, start, sid] each, sorted; before the first update, the one restored."""
        if self.prev is None:
            return sorted([pid, start, sid] for (pid, start), sid in self._listed.items())
        return sorted([pid, start, p.sid] for (pid, start), p in self.prev.items())

    def export(self) -> dict[int, set[SKey]]:
        return {sid: set(o) for sid, o in self.seen.items()}

    def _assign(self, snap: dict[PKey, Proc], new_pids: tuple[int, int | None] | None = None,
                still_holds=None, listed_at: int | None = None,
                listing: tuple[int, int | None] | None = None) -> None:
        alive_sids = self._alive = {p.sid for p in snap.values()}
        prev = self.prev or {}
        self.first_seen = {k: n for k, n in self.first_seen.items() if k in snap}
        # a listed process can only have been replaced by another with its pid if the pid was handed out during the
        # listing; when the counter could not be read before it, every pid handed out since the last sample
        self._listing = listing if listing is not None else new_pids
        self._still_holds, self._snap, self._gone = still_holds, snap, {}
        self._here, self._listed_at, self._in_sid, self._unsure = {}, listed_at, {}, set()
        for k, p in snap.items():
            self._in_sid.setdefault(p.sid, []).append(k)
        for k, p in snap.items():
            self.first_seen.setdefault(k, self.n)
            if p.agent is not None and k in prev and prev[k].agent != p.agent:  # it exec'd into this agent
                self.took_over[k] = self.n
        # an id held by a process in it at both samples was never free, so it was not reused: when a re-check
        # is given, the process must still hold it after the listing (it may have exited while listed)
        both: dict[int, list] = {}
        for k, p in snap.items():
            if k in prev and prev[k].sid == p.sid:
                both.setdefault(p.sid, []).append(k)

        def kept(i: int) -> bool:
            if not _handed_out(i, new_pids):
                return True
            if still_holds is None:
                return i in both
            return any(still_holds(k[0], k[1], i) for k in both.get(i, ()))
        self.led = {i: s for i, s in self.led.items() if i in alive_sids and kept(i)}
        # a takeover is kept while its session lives on through a member or an id it led, also after the root
        # exits: the processes that were running before it must stay out for as long as they can join
        live = {s[1:] for s in self.led.values()} | {self.members[k][1:] for k in snap if k in self.members}
        self.took_over = {r: n for r, n in self.took_over.items() if r in live or r in snap}
        self.seen = {i: o for i, o in self.seen.items() if i in alive_sids}
        self.mixed &= alive_sids
        kids: dict[int, list] = {}
        for k, p in snap.items():
            kids.setdefault(p.ppid, []).append(k)
        self._by_pid = {p.pid: k for k, p in snap.items()}
        live_agents, earlier = set(), None
        for k, p in snap.items():  # an agent is always the root of its own session, also after an exec
            if p.agent is not None:
                s = self.members[k] = (p.agent, p.pid, p.start)
                live_agents.add(s)
                if s not in self.born:  # the id it started in, read once: its parent may move later
                    if earlier is None:  # the earlier sample: the previous snapshot, or at the first update after
                        # a clean stop the listing saved then (AIM-10); built once, and only for a new agent session
                        earlier = {q: v.sid for q, v in prev.items()} if self.prev is not None else self._listed
                    if k in earlier:  # seen before it became this agent: the id its own process was in then (it may
                        # have left a process there and called setsid() since), unless a process the earlier sample
                        # did not list, started after this one, now has that pid: Linux hands out no pid still used
                        # as a session id, so that session had ended and its number leads an unrelated one (a leader
                        # the earlier listing missed started before every process in its session, this one too)
                        x = earlier[k]
                        now = self._by_pid.get(x)
                        self.born[s] = None if now is not None and now not in earlier and now[1] > k[1] else x
                    else:
                        starter = self._by_pid.get(p.ppid)
                        self.born[s] = snap[starter].sid if starter is not None else None
        # a starting id that ended is forgotten: its number may lead an unrelated session later
        self.born = {s: (b if b in alive_sids else None) for s, b in self.born.items() if s in live_agents}
        # first every process that descends from a member, whatever order the processes are listed in, so
        # the mixed mark below sees every session present in each session id
        self._spread([k for k in snap if k in self.members], snap, kids)
        self._note_mixed(snap)  # against the last leaders: a leading shell that exec'd into an agent
        self._settle(snap)
        # then a background job whose shell exited before we saw it (`cmd &`, nohup): every process in a
        # session descends from its leader, so a member-led session id that no other agent session has
        # touched holds only that session's kin. After each join, leaders and mixed ids are brought up to
        # date before the next one (a joined job may lead a new session id holding a nested agent), and
        # the pass repeats until nothing joins (a joined job may lead the id of an older process).
        joined = True
        while joined:
            joined = False
            # an id holding a process the takeover left out is closed, as a mixed id: a process that shows up there
            # later may be that process's worker, which it forked before exiting or through a short-lived child
            for k, p in snap.items():
                if k not in self.members and p.sid in self.led and p.sid not in self.mixed \
                        and self._left_out(k, self.led[p.sid]):
                    self.mixed.add(p.sid)
            for k in sorted(snap, key=lambda k: snap[k].start):
                p = snap[k]
                if k not in self.members and k not in self._unsure and p.sid in self.led and p.sid not in self.mixed \
                        and self._may_join(k, self.led[p.sid]):
                    self.members[k] = self.led[p.sid]
                    self._spread([k], snap, kids)
                    self._settle(snap)
                    joined = True

    def _left_out(self, k: PKey, s: SKey) -> bool:
        """Whether k was already running when the root of s exec'd into its agent: first seen at the takeover
        update or before it (the same update: order unknown)."""
        t = self.took_over.get(s[1:])  # the root's takeover: also the session it left, which shares it
        return t is not None and self.first_seen[k] <= t

    def _may_join(self, k: PKey, s: SKey) -> bool:
        """Not through the id of a leader that exec'd into this agent after k was already running (a process it
        starts later there is kept out by closing that id)."""
        return not self._left_out(k, s)

    def _may_have_been_in(self, sid: int, s: SKey) -> None:
        seen = self.seen.setdefault(sid, set())
        seen.add(s)
        if sid in self.led:
            seen.add(self.led[sid])
        if len(seen) > 1:
            self.mixed.add(sid)

    def _settle(self, snap: dict[PKey, Proc]) -> None:
        """Record the session ids led by members, then mark the mixed ones against those leaders."""
        self._lead(snap)
        self._note_mixed(snap)

    def _spread(self, roots: list, snap: dict[PKey, Proc], kids: dict[int, list]) -> None:
        """Every non-agent descendant of the roots that is not yet a member joins its parent's session."""
        todo = list(roots)
        while todo:
            k = todo.pop()
            for c in kids.get(snap[k].pid, ()):
                if c not in self.members and snap[c].agent is None:
                    if not self._is_parent(k, c):
                        # unsure whose child it is: it joins nobody this update, also not through its id, and the
                        # listed parent's session counts as having been in that id, so that no other agent session
                        # takes it through the id later (its parent may have been an agent that left the id)
                        self._unsure.add(c)
                        self._may_have_been_in(snap[c].sid, self.members[k])
                        continue
                    self.members[c] = self.members[k]
                    todo.append(c)

    def _is_parent(self, k: PKey, c: PKey) -> bool:
        """Whether the listed process k, whose pid is c's parent pid, is c's parent. Not when k started after c (a
        parent always starts first), nor, for a new c when k's pid was handed out during the listing, when k is
        gone at the re-check or both started in one tick during the listing: k may have exited during the listing
        and its pid gone to c's real parent. k alive at the re-check is the parent also in another session by then
        (it may have called setsid())."""
        if self._snap[k].start > self._snap[c].start:
            return False
        if self.first_seen[c] < self.n or not _handed_out(k[0], self._listing):
            return True
        at = self._listed_at
        if at is not None and self._snap[k].start == self._snap[c].start >= at:
            return False  # both started in one tick during the listing: the order is unknown
        if self._still_holds is None:
            return True
        if k not in self._here:
            self._here[k] = self._still_holds(k[0], k[1], None)
        return self._here[k]

    def _lead(self, snap: dict[PKey, Proc]) -> None:
        for k, p in snap.items():
            s = self.members.get(k)
            if s is not None and p.pid == p.sid:
                if self._gone_since_listed(k, p):
                    continue  # listed, then gone and its id handed out again before the listing ended
                self.led[p.pid] = s

    def _gone_since_listed(self, k: PKey, p: Proc) -> bool:
        """For a leader whose id was handed out during the listing: whether the re-check finds neither it nor a
        process listed in its id that started before the listing began still holding the id. Such a process proves
        the id was not freed during the listing, so the leader listed is its leader also when it has exited since."""
        if self._still_holds is None or not _handed_out(p.sid, self._listing):
            return False
        if p.sid not in self._gone:
            at = self._listed_at
            holders = [k] + ([h for h in self._in_sid.get(p.sid, ()) if h != k and h[1] < at] if at is not None else [])
            self._gone[p.sid] = not any(self._still_holds(h[0], h[1], p.sid) for h in holders)
        return self._gone[p.sid]

    def _note_mixed(self, snap: dict[PKey, Proc]) -> None:
        """A session id is mixed once the agent sessions that have been in it, at the same time or one after
        the other, are more than one: its live members' sessions, the session whose member led it, and every
        agent started from a process in it (an agent may move to its own session before any sample sees it
        there: a nested agent, or its orphan's session, also when the shell that started it exited unseen,
        or a leading shell that later execs an agent). Nobody joins through a mixed id, also after that agent
        exits, until the id disappears: an orphan there may be the nested agent's."""
        owners: dict[int, set] = {}
        for k, p in snap.items():
            s = self.members.get(k)
            if s is not None:
                owners.setdefault(p.sid, set()).add(s)
                b = self.born.get(s) if p.agent is not None else None
                if b is not None and b in self._alive:  # an agent has been in the id it was started in
                    owners.setdefault(b, set()).add(s)
        for sid, o in owners.items():
            seen = self.seen.setdefault(sid, set())
            seen |= o
            if sid in self.led:
                seen.add(self.led[sid])
            if len(seen) > 1:
                self.mixed.add(sid)

    def update(self, snap: dict[PKey, Proc], new_pids: tuple[int, int | None] | None = None,
               still_holds=None, listed_at: int | None = None,
               listing: tuple[int, int | None] | None = None) -> dict[SKey, Delta]:
        """new_pids: (after, upto), the pids the kernel handed out since the previous snapshot was taken, the
        cyclic range after < pid <= upto; upto None: every pid (the counter could not be read after the
        listing); None when unknown. listing: the same for the pids handed out during this listing, or None when
        the counter could not be read before it (new_pids stands in). still_holds(pid, start, sid): whether a
        process still holds an id after the listing (sid None: whether it is still alive, in any session).
        listed_at: the clock tick (the unit of Proc.start) under way when the listing began, or None.
        A session id in it may have been reused for a new
        session (Linux never hands out a pid still used as a session id), so nobody joins through it on the
        strength of an earlier leader; what it has held still counts (a reused id may stay mixed: a missed
        write, never one credited to the wrong agent)."""
        prev = self.prev
        if prev is not None:
            snap = {k: carry_hidden(p, prev.get(k)) for k, p in snap.items()}
        self.n += 1
        self._assign(snap, new_pids, still_holds, listed_at, listing)
        self.prev = snap
        self._listed = {}  # the saved listing stands in for the first update only; free its memory
        live_sessions = {self.members[k] for k in snap if k in self.members}
        out: dict[SKey, Delta] = {}
        if prev is not None:
            selfs = dict.fromkeys(live_sessions, 0)
            kids = dict.fromkeys(live_sessions, 0)
            for k, p in snap.items():
                s = self.members.get(k)
                if s is None:
                    continue
                grew = thread_growth(p, prev.get(k))
                if s[1:] == k:
                    selfs[s] += grew
                else:
                    kids[s] += grew
            out = {s: Delta(selfs[s], kids[s]) for s in live_sessions}
        for k in [k for k in self.members if k not in snap]:
            del self.members[k]
        self._refresh_info(snap)
        return out

    def _refresh_info(self, snap) -> None:
        info: dict[SKey, SessionInfo] = {}
        for k, s in self.members.items():
            if s not in info:
                old = self.info.get(s)
                info[s] = SessionInfo(agent=s[0], pid=s[1], cwd=old.cwd if old else "?")
            info[s].member_pids.append(k[0])
            if k == s[1:] and snap[k].cwd != "?":
                info[s].cwd = snap[k].cwd
        for i in info.values():
            i.member_pids.sort()
        self.info = info

    def session_info(self, s: SKey) -> SessionInfo | None:
        return self.info.get(s)
