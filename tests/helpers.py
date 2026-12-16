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


def proc(pid, ppid, write=0, comm="bash", start=None, agent=False, cwd="/w", threads=None):
    """A process; by default one thread (tid = pid) whose counter is `write`."""
    if threads is None:
        threads = [(pid, write)]
    return Proc(pid=pid, ppid=ppid, start=start if start is not None else pid * 10, comm=comm, cwd=cwd,
                agent=comm if agent else None, threads=tuple(threads))


def snap(*procs):
    return {(p.pid, p.start): p for p in procs}
