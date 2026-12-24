"""One monitoring step: snapshot, attribute, log, evaluate, send. The CLI calls it every 60 seconds."""
from __future__ import annotations

import sys
import time

from agent_io_monitor import notify, procfs, store
from agent_io_monitor.attribution import Tracker
from agent_io_monitor.rules import Evaluator, local_day
from agent_io_monitor.store import Store


def log(msg: str) -> None:
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}", file=sys.stderr, flush=True)


DRIVE_EVERY_S = 3600


class Monitor:
    def __init__(self, store: Store, snapshot_fn=procfs.snapshot, disk_fn=procfs.disk_written_bytes,
                 send_fn=notify.send, files_fn=procfs.writable_files, evaluator: Evaluator | None = None,
                 limits: dict | None = None, last_pid_fn=None, boot_fn=procfs.boot_id, recheck_fn=None,
                 ticks_fn=None, rank_fn=procfs.rank_files, drive_fn=None) -> None:
        """last_pid_fn: the kernel's last handed-out pid (procfs.last_pid in the service), so a reused session
        id is noticed; None leaves it out (fake snapshots in tests, where a real counter could hit a fake id).
        boot_fn: this boot's id; what each session id has held is kept over a restart in the same boot.
        recheck_fn(pid, start, sid): whether a process still holds a session id after the listing, or with sid
        None whether it is still alive (procfs.still_holds in the service), so an id or a parent's pid freed and
        handed out again during a listing is noticed.
        ticks_fn: the kernel clock tick under way (procfs.boot_ticks in the service), read just before each listing, so
        a process that started before the listing can vouch that its session id was not freed during it.
        rank_fn(offsets): the files of an alert, most recently modified first (procfs.rank_files on Linux,
        darwin.rank_files on macOS, which reads the mount table through getfsstat).
        drive_fn(): the drive's SMART line for alerts, or None (smart.alert_line in the service, AIM-28); read at most
        once every DRIVE_EVERY_S on the steady clock, so a send that fails and retries each minute does not run
        smartctl each minute. None leaves the line out.
        """
        self.store = store
        self.snapshot_fn = snapshot_fn
        self.disk_fn = disk_fn
        self.send_fn = send_fn
        self.files_fn = files_fn
        self.rank_fn = rank_fn
        self.drive_fn = drive_fn
        self.drive_at: float | None = None
        self.drive: str | None = None
        self.tracker = Tracker()
        self.evaluator = evaluator
        self.limits = dict(limits or {})  # Evaluator thresholds; tests only, the defaults live in rules.py
        self.prev_t: float | None = None
        self.prev_mono: float | None = None
        self.prev_disk: int | None = None
        self.pruned_for: str | None = None
        self.day_agents: dict[str, dict[str, int]] = {}
        self.last_pid_fn = last_pid_fn
        self.recheck_fn = recheck_fn
        self.ticks_fn = ticks_fn
        self.boot_fn = boot_fn
        self.pid_mark: int | None = None  # last pid handed out before the previous successful snapshot
        self.boot: str | None = None
        self.loaded = False
        self.saved: dict | None = None
        self.save_failing = False
        self.trim_logged = False
        self.pid_warned = False

    def _drive_line(self, mono: float) -> str | None:
        if self.drive_fn is None:
            return None
        if self.drive_at is None or not 0 <= mono - self.drive_at < DRIVE_EVERY_S:
            try:
                self.drive = self.drive_fn()
            except Exception as e:  # never cost the alert itself
                log(f"cannot read the drive's SMART figures: {type(e).__name__}")
                self.drive = None
            self.drive_at = mono
        return self.drive

    def _load_sessions(self) -> None:
        """On the first step: take back what each session id had held, when it was saved in this boot."""
        self.loaded = True
        boot = self.boot_fn()
        if boot is None:
            log("cannot read the boot id: session state is not kept over a restart")
            return
        try:
            self._restore(boot)
        except Exception:  # even its warning failed: start empty, as for a malformed file
            pass
        # known only once the load has finished: a SIGTERM (SystemExit) inside it skips this, so the stop save
        # writes nothing instead of an empty state over the file (AIM-11)
        self.boot = boot

    def _restore(self, boot: str) -> None:
        try:  # a hand-edited or foreign file must never stop sampling
            data = self.store.load_sessions()
            if data is None or data["boot"] != boot:
                return
            seen = {int(sid): {(a, pid, start) for a, pid, start in sessions} for sid, sessions in data["seen"].items()}
            listed = data.get("listed")  # written at a clean stop (AIM-10); absent after a crash or from older versions
        except Exception as e:
            log(f"cannot read the session state, starting empty: {type(e).__name__}: {str(e)[:200]}")
            return
        self.tracker.restore(seen, listed)

    def _session_data(self) -> dict:
        seen = self.tracker.export()
        return {"boot": self.boot, "seen": {str(sid): sorted([list(s) for s in o]) for sid, o in sorted(seen.items())}}

    def save_on_stop(self) -> None:
        """At SIGTERM (systemctl stop or restart): the state file once more, with the last listing, so the first
        sample after a start in this boot still knows the id each process was in (AIM-10). Never raises."""
        try:
            # no boot id, or stopped before the load finished: the file still holds what the last stop saved
            if self.boot is None:
                return
            data = self._session_data()
            listed = data | {"listed": self.tracker.listing()}
            if len(Store.encode_sessions(listed)) <= store.MAX_SESSIONS_BYTES:
                data = listed
            else:  # the next start would refuse the whole file: keep the history, lose the rule (AIM-11)
                log(f"the last listing would take the session state over {store.MAX_SESSIONS_BYTES} bytes: "
                    "saved without it")
            self.store.save_sessions(self._fit(data))
        except Exception as e:
            log(f"cannot save the session state at stop: {type(e).__name__}: {e}")

    def _fit(self, data: dict) -> dict:
        """What is written: data, or with seen cut to the lowest-numbered ids that fit MAX_SESSIONS_BYTES (AIM-12)."""
        cap = store.MAX_SESSIONS_BYTES
        if len(Store.encode_sessions(data)) <= cap:
            return data
        ids = sorted(data["seen"], key=int)
        room = cap - len(Store.encode_sessions({**data, "seen": {}}))
        kept, used = 0, -1  # -1: the first piece has no comma before it
        for sid in ids:
            piece = len(Store.encode_sessions({sid: data["seen"][sid]})) - 2  # without the braces
            if used + 1 + piece > room:
                break
            kept, used = kept + 1, used + 1 + piece
        out = {**data, "seen": {sid: data["seen"][sid] for sid in ids[:kept]}}
        while kept and len(Store.encode_sessions(out)) > cap:  # must not happen: never write an over-cap file
            kept -= 1
            out["seen"] = {sid: data["seen"][sid] for sid in ids[:kept]}
        if not self.trim_logged:
            self.trim_logged = True
            log(f"session state over {cap} bytes: saved {kept} of {len(ids)} session ids")
        return out

    def _save_sessions(self) -> None:
        if self.boot is None:
            return
        data = self._session_data()
        if data == self.saved:
            return
        try:
            self.store.save_sessions(self._fit(data))
        except Exception as e:
            if not self.save_failing:
                log(f"cannot save the session state: {type(e).__name__}: {e}")
            self.save_failing = True
            return
        self.saved, self.save_failing = data, False

    def _evaluator(self, t: float) -> Evaluator:
        if self.evaluator is None:
            day = local_day(t)
            base, last_sent, days = {}, {}, set()
            try:  # a restart keeps today's total and what was already sent
                base = {day: self.store.day_total(day)}
                last_sent, days = self.store.sent_state()
            except Exception as e:
                log(f"cannot read the log: {type(e).__name__}: {e}")
            self.evaluator = Evaluator(day_base=base, last_sent=last_sent,
                                       daily_sent_for=day if day in days else None, **self.limits)
        return self.evaluator

    def step(self, t: float, mono: float | None = None) -> None:
        """t: wall time (log rows, days, repeats); mono: steady clock for the rate window (t when None)."""
        mono = t if mono is None else mono
        evaluator = self._evaluator(t)
        if not self.loaded:
            self._load_sessions()
        before = self.last_pid_fn() if self.last_pid_fn else None
        if self.last_pid_fn and before is None and not self.pid_warned:
            log("cannot read the kernel's last pid: a reused session id is not noticed")
            self.pid_warned = True
        listed_at = self.ticks_fn() if self.ticks_fn else None
        try:
            snap = self.snapshot_fn()
        except procfs.SnapshotError as e:  # incomplete: skip; the next sample covers both intervals
            log(f"snapshot skipped: {e}")
            return
        after = self.last_pid_fn() if self.last_pid_fn else None
        disk = self.disk_fn()
        # every pid handed out since the previous listing began, so a session id reused during it is covered
        # (mark, None): the counter could not be read after the listing, so any id may have been reused
        new_pids = (self.pid_mark, after) if self.pid_mark is not None else None
        # the pids handed out during this listing: only these can have replaced a listed parent or leader
        listing = (before, after) if before is not None else None
        deltas = self.tracker.update(snap, new_pids, self.recheck_fn, listed_at, listing)
        if before is not None:  # else keep the older mark: a wider range only drops more leader records
            self.pid_mark = before
        self._save_sessions()
        prev_t, prev_disk, prev_mono = self.prev_t, self.prev_disk, self.prev_mono
        # disk None: the whole-disk total could not be read (macOS, before a first good ioreg): this sample logs 0 and
        # the next known total is measured from the last known one, never from boot
        self.prev_t, self.prev_disk, self.prev_mono = t, disk if disk is not None else prev_disk, mono
        if prev_t is None:  # baseline
            return
        disk_delta = disk - prev_disk if disk is not None and prev_disk is not None and disk >= prev_disk else 0

        day = local_day(t)
        rows = []
        per_agent = self.day_agents.setdefault(day, {})
        for k, d in deltas.items():
            info = self.tracker.session_info(k)
            rows.append({"agent": k[0], "pid": k[1], "start": k[2], "cwd": info.cwd if info else "?",
                         "self": d.self_bytes, "children": d.children_bytes})
            per_agent[k[0]] = per_agent.get(k[0], 0) + d.total
        try:
            if self.pruned_for != day:
                self.store.prune(day)
                self.pruned_for = day
            self.store.append_sample(t, disk_delta, rows)
        except Exception as e:
            log(f"cannot write sample: {type(e).__name__}: {e}")

        for alert in evaluator.feed(prev_t, t, deltas, m0=prev_mono, m1=mono):
            if alert.rule == "rate":
                info = self.tracker.session_info(alert.key)
                pids = info.member_pids if info else [alert.key[1]]
                offsets: dict[str, int] = {}
                for pid in pids:
                    for path, pos in self.files_fn(pid):
                        offsets[path] = max(pos, offsets.get(path, 0))
                files = self.rank_fn(offsets)
                text = notify.format_rate(alert, info.cwd if info else "?", files, drive=self._drive_line(mono))
            else:
                try:
                    rep = self.store.report(alert.day)
                except Exception:
                    rep = None
                agents = rep["agents"] if rep else per_agent  # the log also covers time before a restart
                top = sorted(agents.items(), key=lambda x: -x[1])
                text = notify.format_daily(alert, alert.day, top, evaluator.daily_limit, drive=self._drive_line(mono))
            ok, err = self.send_fn(text)
            if ok:
                evaluator.mark_sent(alert, t)
            else:
                log(f"alert not sent ({alert.rule}): {err}")
            row = {"t": int(t), "rule": alert.rule, "agent": alert.key[0] if alert.key else None,
                   "pid": alert.key[1] if alert.key else None, "start": alert.key[2] if alert.key else None,
                   "day": alert.day, "rate_gbh": round(alert.rate_bph / 1e9, 3), "bytes": alert.bytes,
                   "sent": ok, "error": err}
            try:
                self.store.append_alert(row)
            except Exception as e:
                log(f"cannot write alert: {type(e).__name__}: {e}")
