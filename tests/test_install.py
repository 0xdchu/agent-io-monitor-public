"""AIM-17: install.sh runs from throwaway checkouts, with a temporary home and a stand-in `systemctl`, so the live
service is never touched. The stand-in answers `show` the way the real systemd of the owner's machine did in the
AIM-17 probes: drop-ins after the unit (last assignment wins), spaces around `=`, `%%` and `%h` decoded, the `-`
prefix shown as `!`, an unknown unit as LoadState=not-found. It models a unit that is stopped or already
reloaded: for a running unit edited on disk, real systemd answers NeedDaemonReload=yes with the old folder, which
install.sh refuses too (tested with a canned answer)."""
import os
import stat
import subprocess
import sys
import unittest
from pathlib import Path

from tests.helpers import temp_dir

REPO = Path(__file__).resolve().parent.parent
UNIT = "agent-io-monitor.service"

FAKE_SYSTEMCTL = r'''#!/usr/bin/env python3
import os, re, sys
from pathlib import Path
home = Path(os.environ["HOME"])
args = sys.argv[1:]
with open(home / "systemctl.log", "a") as f:
    f.write(" ".join(args) + "\n")
if "show" not in args:
    sys.exit(0)
props = [args[i + 1] for i, a in enumerate(args) if a == "-p"]
first = home / "show-first"
if first.exists():
    answer = first.read_text()
    first.unlink()
    if answer == "FAIL":
        sys.exit(1)
    sys.stdout.write(answer)
    sys.exit(0)
after = home / "show-after-reload"
if after.exists() and "--user daemon-reload" in (home / "systemctl.log").read_text().splitlines():
    sys.stdout.write(after.read_text())
    sys.exit(0)
unit = home / ".config/systemd/user/agent-io-monitor.service"
values = {"LoadState": "not-found", "NeedDaemonReload": "no", "WorkingDirectory": "", "DropInPaths": ""}
if unit.exists():
    values["LoadState"] = "loaded"
    files = [unit] + sorted(Path(str(unit) + ".d").glob("*.conf"))
    values["DropInPaths"] = " ".join(str(f) for f in files[1:])
    for f in files:
        for line in f.read_text().splitlines():
            m = re.match(r"\s*WorkingDirectory\s*=\s*(.*?)\s*$", line)
            if m:
                v = re.sub(r"%(.)", lambda x: "%" if x.group(1) == "%" else str(home) if x.group(1) == "h" else x.group(0), m.group(1))
                values["WorkingDirectory"] = "!" + v[1:] if v.startswith("-") else v
for p in props:
    print(f"{p}={values[p]}")
'''


@unittest.skipUnless(sys.platform.startswith("linux"), "install.sh is the systemd installer (Linux)")
class InstallTest(unittest.TestCase):
    def setUp(self):
        self.root = temp_dir(self)
        self.home = self.root / "home"
        self.home.mkdir()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        fake = self.bin / "systemctl"
        fake.write_text(FAKE_SYSTEMCTL)
        fake.chmod(0o755)

    # helpers
    def checkout(self, path: Path) -> Path:
        (path / "agent_io_monitor").mkdir(parents=True)
        (path / "agent_io_monitor" / "__main__.py").write_text("")
        (path / "systemd").mkdir()
        (path / "systemd" / UNIT).write_text((REPO / "systemd" / UNIT).read_text())
        (path / "install.sh").write_text((REPO / "install.sh").read_text())
        return path

    def run_install(self, checkout: Path, *args, home=None):
        home = home or self.home
        env = dict(os.environ, HOME=str(home), PATH=f"{self.bin}:{os.environ['PATH']}")
        return subprocess.run(["bash", str(checkout / "install.sh"), *args], cwd="/", env=env,
                              capture_output=True, text=True, timeout=30)

    def unit(self, home=None) -> Path:
        return (home or self.home) / ".config" / "systemd" / "user" / UNIT

    def write_unit(self, text, home=None):
        u = self.unit(home)
        u.parent.mkdir(parents=True, exist_ok=True)
        u.write_text(text)

    def working_dir_line(self, home=None):
        return [l for l in self.unit(home).read_text().splitlines() if l.startswith("WorkingDirectory")]

    def log(self, home=None):
        p = (home or self.home) / "systemctl.log"
        return p.read_text().splitlines() if p.exists() else []

    def restarted(self, home=None):
        return any(l.startswith("--user restart") for l in self.log(home))

    def assertInstalled(self, r, checkout, home=None):
        self.assertEqual(r.returncode, 0, r.stderr)
        escaped = str(checkout).replace("%", "%%")
        self.assertEqual(self.working_dir_line(home), [f"WorkingDirectory={escaped}"])
        self.assertTrue(self.restarted(home))

    def assertRefused(self, r, code, *words, home=None):
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        for w in words:
            self.assertIn(w, r.stderr)
        self.assertFalse(self.restarted(home))

    # main path
    def test_fresh_install_writes_the_unit_for_this_checkout(self):
        c = self.checkout(self.root / "dir with space" / "100%x" / "agent-io-monitor")
        r = self.run_install(c)
        self.assertInstalled(r, c)
        self.assertEqual(stat.S_IMODE(self.unit().stat().st_mode), 0o644)
        calls = [l for l in self.log() if not l.startswith("--user show")]
        self.assertEqual(calls, ["--user daemon-reload", "--user enable --now agent-io-monitor.service",
                                 "--user restart agent-io-monitor.service",
                                 "--user --no-pager status agent-io-monitor.service"])
        self.assertEqual(sorted(p.name for p in self.unit().parent.iterdir()), [UNIT])

    def test_same_folder_again_needs_no_flag(self):
        c = self.checkout(self.root / "a" / "agent-io-monitor")
        self.assertInstalled(self.run_install(c), c)
        self.assertInstalled(self.run_install(c), c)

    def test_a_folder_named_with_percent_h_installs_twice(self):
        c = self.checkout(self.root / "100%hot" / "agent-io-monitor")
        self.assertInstalled(self.run_install(c), c)
        self.assertInstalled(self.run_install(c), c)

    # another folder
    def test_another_folder_is_refused_without_move_and_the_unit_is_unchanged(self):
        a = self.checkout(self.root / "a" / "agent-io-monitor")
        b = self.checkout(self.root / "b" / "agent-io-monitor")
        self.assertInstalled(self.run_install(a), a)
        before = self.unit().read_bytes()
        (self.home / "systemctl.log").unlink()
        r = self.run_install(b)
        self.assertRefused(r, 1, "already runs", str(a), "--move")
        self.assertEqual(self.unit().read_bytes(), before)
        self.assertNotIn("--user daemon-reload", self.log())
        self.assertInstalled(self.run_install(b, "--move"), b)

    def test_spaces_around_equals_are_seen(self):
        other = self.root / "other"
        other.mkdir()
        self.write_unit(f"[Service]\nWorkingDirectory = {other}\n")
        c = self.checkout(self.root / "a" / "agent-io-monitor")
        self.assertRefused(self.run_install(c), 1, "already runs", str(other))

    def test_a_drop_in_that_sets_another_folder_is_seen(self):
        c = self.checkout(self.root / "a" / "agent-io-monitor")
        self.assertInstalled(self.run_install(c), c)
        other = self.root / "other"
        other.mkdir()
        d = Path(str(self.unit()) + ".d")
        d.mkdir()
        (d / "override.conf").write_text(f"[Service]\nWorkingDirectory={other}\n")
        (self.home / "systemctl.log").unlink()
        self.assertRefused(self.run_install(c), 1, "already runs", str(other))

    def test_a_drop_in_that_wins_after_move_stops_before_the_restart(self):
        a = self.checkout(self.root / "a" / "agent-io-monitor")
        self.assertInstalled(self.run_install(a), a)
        d = Path(str(self.unit()) + ".d")
        d.mkdir()
        (d / "override.conf").write_text(f"[Service]\nWorkingDirectory={a}\n")
        b = self.checkout(self.root / "b" / "agent-io-monitor")
        (self.home / "systemctl.log").unlink()
        r = self.run_install(b, "--move")
        self.assertRefused(r, 1, "drop-in", str(a), str(d / "override.conf"))

    def test_no_folder_named_after_the_reload_stops_before_the_restart(self):
        c = self.checkout(self.root / "a" / "agent-io-monitor")
        (self.home / "show-after-reload").write_text("WorkingDirectory=\n")
        self.assertRefused(self.run_install(c), 1, "names no folder")

    def test_an_old_percent_h_unit_counts_as_the_same_folder_with_an_ampersand_in_home(self):
        home = self.root / "h&me"
        home.mkdir()
        c = self.checkout(home / "work" / "agent-io-monitor")
        self.write_unit("[Service]\nWorkingDirectory=%h/work/agent-io-monitor\n", home=home)
        self.assertInstalled(self.run_install(c, home=home), c, home=home)

    def test_a_symlinked_spelling_of_the_same_folder_is_the_same_folder(self):
        real = self.root / "real"
        c = self.checkout(real / "agent-io-monitor")
        link = self.root / "link"
        link.symlink_to(real)
        self.write_unit(f"[Service]\nWorkingDirectory={link}/agent-io-monitor\n")
        self.assertInstalled(self.run_install(c), c)

    def test_a_folder_that_no_longer_exists_counts_as_another_folder(self):
        gone = self.root / "gone" / "agent-io-monitor"
        self.write_unit(f"[Service]\nWorkingDirectory={gone}\n")
        c = self.checkout(self.root / "a" / "agent-io-monitor")
        self.assertRefused(self.run_install(c), 1, "no longer exists", str(gone), "--move")
        self.assertInstalled(self.run_install(c, "--move"), c)

    # systemd's own markers
    def test_the_missing_ok_marker_is_dropped(self):
        c = self.checkout(self.root / "a" / "agent-io-monitor")
        self.write_unit(f"[Service]\nWorkingDirectory=-{c}\n")
        self.assertInstalled(self.run_install(c), c)

    def test_tilde_is_the_home_folder(self):
        c = self.checkout(self.home)
        self.write_unit("[Service]\nWorkingDirectory=~\n")
        self.assertInstalled(self.run_install(c), c)

    # cannot tell
    def cannot_tell(self, answer, *words):
        c = self.checkout(self.root / "a" / "agent-io-monitor")
        self.write_unit(f"[Service]\nWorkingDirectory={c}\n")
        (self.home / "show-first").write_text(answer)
        self.assertRefused(self.run_install(c), 1, "--move", *words)
        (self.home / "show-first").write_text(answer)
        self.assertInstalled(self.run_install(c, "--move"), c)

    def test_systemd_not_answering_with_a_unit_file_needs_move(self):
        self.cannot_tell("FAIL", "cannot tell")

    def test_a_unit_file_systemd_does_not_know_needs_move(self):
        self.cannot_tell("LoadState=not-found\nNeedDaemonReload=no\nWorkingDirectory=\n", "cannot tell")

    def test_a_unit_waiting_for_daemon_reload_needs_move(self):
        self.cannot_tell("LoadState=loaded\nNeedDaemonReload=yes\nWorkingDirectory=/x\n", "daemon-reload")

    def test_a_masked_unit_needs_move(self):
        self.cannot_tell("LoadState=masked\nNeedDaemonReload=no\nWorkingDirectory=\n", "cannot tell")

    def test_a_unit_without_a_working_directory_needs_move(self):
        self.cannot_tell("LoadState=loaded\nNeedDaemonReload=no\nWorkingDirectory=\n", "cannot tell")

    def test_systemd_not_answering_without_a_unit_file_is_a_fresh_install(self):
        c = self.checkout(self.root / "a" / "agent-io-monitor")
        (self.home / "show-first").write_text("FAIL")
        self.assertInstalled(self.run_install(c), c)

    # refused names and arguments
    def test_folder_names_systemd_would_misread_are_refused(self):
        for name in ("ends in space ", "ends in tab\t", "back\\slash", "new\nline"):
            with self.subTest(name=name):
                c = self.checkout(self.root / name / "x")
                c2 = c.parent  # the checkout folder itself carries the name
                for p in c.iterdir():
                    p.rename(c2 / p.name)
                c.rmdir()
                r = self.run_install(c2)
                self.assertRefused(r, 2, "folder name")
                self.assertFalse(self.unit().exists())

    def test_bad_arguments_and_not_a_checkout_exit_2(self):
        c = self.checkout(self.root / "a" / "agent-io-monitor")
        self.assertRefused(self.run_install(c, "--foo"), 2, "usage")
        self.assertRefused(self.run_install(c, "--move", "x"), 2, "usage")
        lone = self.root / "lone"
        lone.mkdir()
        (lone / "install.sh").write_text((REPO / "install.sh").read_text())
        self.assertRefused(self.run_install(lone), 2, "not an agent-io-monitor checkout")
        self.assertFalse(self.unit().exists())


if __name__ == "__main__":
    unittest.main()
