import ctypes, os, sys, time, subprocess
lib = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
class RU(ctypes.Structure):
    _fields_ = [("uuid", ctypes.c_uint8*16)] + [(n, ctypes.c_uint64) for n in (
        "user_time","system_time","pkg_idle_wkups","interrupt_wkups","pageins","wired_size","resident_size",
        "phys_footprint","proc_start_abstime","proc_exit_abstime","child_user_time","child_system_time",
        "child_pkg_idle_wkups","child_interrupt_wkups","child_pageins","child_elapsed_abstime",
        "diskio_bytesread","diskio_byteswritten")]
def ru(pid):
    r = RU()
    if lib.proc_pid_rusage(pid, 2, ctypes.byref(r)) != 0:
        return ("err", ctypes.get_errno())
    return r.diskio_byteswritten, r.proc_start_abstime, bytes(r.uuid).hex()[:8]
if __name__ == "__main__":
    print("self", ru(os.getpid()))
    print("launchd", ru(1))
    for p in map(int, sys.argv[1:]): print(p, ru(p))
