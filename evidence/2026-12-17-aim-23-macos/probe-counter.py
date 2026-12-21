import os, sys, time, subprocess
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from rus import ru
D = "."
# 1 buffered write, no fsync, process stays alive
p = subprocess.Popen([sys.executable, "-c", f"f=open('{D}/a.bin','wb'); f.write(b'x'*200_000_000); f.close(); import time; time.sleep(40)"])
for s in (2, 10, 35):
    time.sleep(s - (0 if s == 2 else prev)); prev = s
    print("buffered, alive, t=%ds" % s, ru(p.pid))
p.kill(); p.wait()
# 2 child reaped: does parent's counter include child's?
par = subprocess.Popen([sys.executable, "-c", f"""
import subprocess,sys,time
time.sleep(2)
subprocess.run([sys.executable,'-c',"import os;f=open('{D}/b.bin','wb');f.write(b'y'*100_000_000);f.flush();os.fsync(f.fileno())"])
time.sleep(10)"""])
time.sleep(1); print("parent before child", ru(par.pid))
time.sleep(8); print("parent after reaped child", ru(par.pid))
par.wait()
# 3 exec
e = subprocess.Popen([sys.executable, "-c", f"import os;f=open('{D}/c.bin','wb');f.write(b'z'*100_000_000);f.flush();os.fsync(f.fileno());import time;time.sleep(3);os.execv('/bin/sleep',['sleep','6'])"])
time.sleep(2.5); print("before exec", ru(e.pid))
time.sleep(2); print("after exec", ru(e.pid))
e.wait()
