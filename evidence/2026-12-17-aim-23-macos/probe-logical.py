"""AIM-23 round 2: ri_diskio_byteswritten against ri_logical_writes (rusage v4, offsets 152 and 232) on this Mac.
Run: python3 -I probe-logical.py <scratch folder>. Each case runs in a child; the counters are read from outside."""
import ctypes, os, subprocess, sys, time
lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
D = sys.argv[1]
os.makedirs(D, exist_ok=True)


def ru(pid):
    buf = (ctypes.c_uint8 * 296)()
    if lib.proc_pid_rusage(pid, 4, buf) != 0:
        return None
    b = bytes(buf)
    return int.from_bytes(b[152:160], sys.byteorder), int.from_bytes(b[232:240], sys.byteorder)


def case(label, code, wait):
    p = subprocess.Popen([sys.executable, "-I", "-c", code, D], stdout=subprocess.DEVNULL)
    time.sleep(1)
    a = ru(p.pid)
    time.sleep(wait)
    b = ru(p.pid)
    print(f"{label:58} diskio {(b[0] - a[0]) / 1e6:7.1f} MB   logical {(b[1] - a[1]) / 1e6:7.1f} MB")
    p.kill()
    p.wait()


H = "import os, sys, time, mmap, subprocess\nD = sys.argv[1]\n"
case("40 files kept open, 4 MB/s for 20 s (80 MB, no fsync)",
     H + "fs = [open(f'{D}/f{i}', 'wb') for i in range(40)]\nwhile True:\n"
     "    [f.write(b'x' * 10_000) or f.flush() for f in fs]\n    time.sleep(0.1)", 20)
case("open, write 30 MB, close (then idle)",
     H + "time.sleep(1.5)\nopen(f'{D}/c', 'wb').write(b'c' * 30_000_000)\ntime.sleep(60)", 4)
case("the same 1 MB rewritten 5 times a second for 10 s",
     H + "f = open(f'{D}/g', 'w+b')\nwhile True:\n    f.seek(0); f.write(b'y' * 1_000_000); f.flush()\n"
     "    time.sleep(0.2)", 10)
case("/dev/null, 20 MB/s for 5 s",
     H + "n = open('/dev/null', 'wb')\nwhile True:\n    n.write(b'z' * 1_000_000); n.flush(); time.sleep(0.05)", 5)
case("parent of a reaped child that wrote 30 MB",
     H + "time.sleep(1.5)\nsubprocess.run([sys.executable, '-c', "
     "f\"open('{D}/k', 'wb').write(b'k' * 30_000_000)\"])\ntime.sleep(60)", 6)
case("30 MB through mmap, then msync",
     H + "time.sleep(1.5)\nf = open(f'{D}/m', 'w+b'); f.truncate(30_000_000)\n"
     "m = mmap.mmap(f.fileno(), 30_000_000)\nm[:] = b'm' * 30_000_000\nm.flush()\ntime.sleep(60)", 5)
case("3,000 new files of 100 bytes (0.3 MB), each closed",
     H + "time.sleep(1.5)\nos.makedirs(f'{D}/s', exist_ok=True)\n"
     "for i in range(3000):\n    open(f'{D}/s/{i}', 'wb').write(b's' * 100)\ntime.sleep(60)", 6)
case("30,000 new files of 1,000 bytes (30 MB), each closed",
     H + "time.sleep(1.5)\nos.makedirs(f'{D}/t', exist_ok=True)\n"
     "for i in range(30000):\n    open(f'{D}/t/{i}', 'wb').write(b't' * 1000)\ntime.sleep(90)", 25)
case("the same 40 MB mmap'd file rewritten at 4 MB/s for 30 s, no msync",
     H + "f = open(f'{D}/r', 'w+b'); f.truncate(40_000_000)\nm = mmap.mmap(f.fileno(), 40_000_000)\n"
     "i = 0\nwhile True:\n    o = (i % 100) * 400_000; m[o:o + 400_000] = b'r' * 400_000; i += 1\n"
     "    time.sleep(0.1)", 30)
p = subprocess.Popen([sys.executable, "-I", "-c", H + "open(f'{D}/e', 'wb').write(b'e' * 20_000_000)\n"
                      "time.sleep(2)\nos.execv('/bin/sleep', ['sleep', '30'])", D], stdout=subprocess.DEVNULL)
time.sleep(1.5)
a = ru(p.pid)
time.sleep(2)
b = ru(p.pid)
print(f"{'20 MB written, then exec (before -> after)':58} diskio {a[0] / 1e6:.1f} -> {b[0] / 1e6:.1f}   "
      f"logical {a[1] / 1e6:.1f} -> {b[1] / 1e6:.1f}")
p.kill()
p.wait()
