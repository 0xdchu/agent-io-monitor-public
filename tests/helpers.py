"""Builders for fake process snapshots used by the tests, and temporary folders that are removed after each test."""
import shutil
import tempfile
from pathlib import Path

from agent_io_monitor.procfs import Proc


def temp_dir(test) -> Path:
    """A new folder that is removed when the test ends. /tmp is a tmpfs with a file-count limit: folders left
    behind by every run (and every mutation run) filled it once (AIM-5)."""
    d = Path(tempfile.mkdtemp(prefix="aim-test-"))
    test.addCleanup(shutil.rmtree, d, True)
    return d


# Guardrail (AIM-20): a config permission check is tested with every single group/other bit, never a few modes.
# Twice a check that looked only at read bits (or read and write) passed tests that used 0644-like modes.
EACH_GROUP_OTHER_BIT = tuple(0o600 | bit for bit in (0o040, 0o020, 0o010, 0o004, 0o002, 0o001))


def proc(pid, ppid, write=0, comm="bash", start=None, agent=False, cwd="/w", threads=None):
    """A process; by default one thread (tid = pid) whose counter is `write`."""
    if threads is None:
        threads = [(pid, write)]
    return Proc(pid=pid, ppid=ppid, start=start if start is not None else pid * 10, comm=comm, cwd=cwd,
                agent=comm if agent else None, threads=tuple(threads))


def snap(*procs):
    return {(p.pid, p.start): p for p in procs}
