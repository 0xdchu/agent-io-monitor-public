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
unit = home / ".config/systemd/user/agent-io-monitor.service"
if args == ["--user", "daemon-reload"]:  # what systemd loads: the unit file as it is at this reload (AIM-18)
    with open(home / "reloads.log", "a") as f:
        f.write((unit.read_text() if unit.exists() else "MISSING") + "\x00")
    n = (home / "reloads.log").read_text().count("\x00")
    if (home / "fail-second-reload").exists() and n >= 2 or (home / "fail-first-reload").exists() and n == 1:
        sys.exit(1)
    if (home / "kill-at-reload").exists():  # the script is killed while systemd reloads
        os.kill(os.getppid(), 15)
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


class OtherSystemTest(unittest.TestCase):
    def test_another_system_is_refused_before_anything_is_written(self):
        root = temp_dir(self)
        home, bin_ = root / "home", root / "bin"
        home.mkdir()
        bin_.mkdir()
        (bin_ / "uname").write_text("#!/bin/sh\necho Darwin\n")
        (bin_ / "systemctl").write_text('#!/bin/sh\necho "$@" >> "$HOME/systemctl.log"\n')
        for f in ("uname", "systemctl"):
            (bin_ / f).chmod(0o755)
        env = dict(os.environ, HOME=str(home), PATH=f"{bin_}:{os.environ['PATH']}")
        r = subprocess.run(["bash", str(REPO / "install.sh")], cwd="/", env=env, capture_output=True, text=True,
                           timeout=30)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("on macOS run ./install-macos.sh", r.stderr)
        self.assertEqual(sorted(p.name for p in home.iterdir()), [])  # no systemctl call, no ~/.config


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

    def reloads(self, home=None):
        """The unit file at each daemon-reload, in order ("MISSING" when there was none)."""
        p = (home or self.home) / "reloads.log"
        return p.read_text().split("\x00")[:-1] if p.exists() else []

    def unit_folder(self, home=None):
        return sorted(p.name for p in self.unit(home).parent.iterdir())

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
        self.assertEqual(self.unit_folder(), [UNIT])  # AIM-18: the copy of the previous unit is removed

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
        before = self.unit().read_text()
        (self.home / "systemctl.log").unlink()
        (self.home / "reloads.log").unlink()
        r = self.run_install(b, "--move")
        self.assertRefused(r, 1, "drop-in", str(a), str(d / "override.conf"), "previous unit file was put back")
        # AIM-18: the unit for a is back on disk and loaded again; nothing else is left in the folder
        self.assertEqual(self.unit().read_text(), before)
        self.assertEqual(len(self.reloads()), 2)
        self.assertIn(f"WorkingDirectory={b}", self.reloads()[0])
        self.assertEqual(self.reloads()[1], before)
        self.assertEqual(self.unit_folder(), [UNIT, UNIT + ".d"])

    def test_no_folder_named_after_the_reload_stops_before_the_restart(self):
        # AIM-18: a first install that fails the check removes the new unit file and reloads without it
        c = self.checkout(self.root / "a" / "agent-io-monitor")
        (self.home / "show-after-reload").write_text("WorkingDirectory=\n")
        self.assertRefused(self.run_install(c), 1, "names no folder", "new unit file was removed")
        self.assertFalse(self.unit().exists())
        self.assertEqual(len(self.reloads()), 2)
        self.assertEqual(self.reloads()[1], "MISSING")
        self.assertEqual(self.unit_folder(), [])

    def drop_in_pins_a_then_move_to_b(self):
        """A unit for a, a drop-in that pins a, then ./install.sh --move from b: the check after the reload fails."""
        a = self.checkout(self.root / "a" / "agent-io-monitor")
        self.assertInstalled(self.run_install(a), a)
        d = Path(str(self.unit()) + ".d")
        d.mkdir()
        (d / "override.conf").write_text(f"[Service]\nWorkingDirectory={a}\n")
        for log in ("systemctl.log", "reloads.log"):  # only what the --move run does
            (self.home / log).unlink()
        return a, self.checkout(self.root / "b" / "agent-io-monitor")

    def test_a_copy_that_cannot_be_put_back_is_kept_and_named(self):
        # AIM-18 review: a failed put-back must not delete the only copy of the previous unit
        import shutil
        a, b = self.drop_in_pins_a_then_move_to_b()
        before = self.unit().read_text()
        mv = self.bin / "mv"
        mv.write_text(f'#!/bin/sh\ncase "$*" in *.prev.*) echo "mv: simulated failure" >&2; exit 1;; esac\n'
                      f'exec {shutil.which("mv")} "$@"\n')
        mv.chmod(0o755)
        r = self.run_install(b, "--move")
        self.assertRefused(r, 1, "could not be put back", "kept in", "drop-ins:")
        kept = [f for f in self.unit().parent.iterdir() if ".prev." in f.name]
        self.assertEqual(len(kept), 1)
        self.assertIn(str(kept[0]), r.stderr)
        self.assertEqual(kept[0].read_text(), before)

    def test_a_failed_second_reload_still_names_the_drop_ins(self):
        # AIM-18 review: the reload after the put-back fails; the unit is back and every line is still printed
        a, b = self.drop_in_pins_a_then_move_to_b()
        before = self.unit().read_text()
        (self.home / "fail-second-reload").write_text("")
        r = self.run_install(b, "--move")
        self.assertRefused(r, 1, "previous unit file was put back", "daemon-reload failed", "drop-ins:")
        self.assertEqual(self.unit().read_text(), before)

    def test_a_failed_first_reload_puts_the_previous_unit_back(self):
        # AIM-18 review 2: the reload of the new unit fails; the previous unit comes back and is loaded again
        a, b = self.drop_in_pins_a_then_move_to_b()
        before = self.unit().read_text()
        (self.home / "fail-first-reload").write_text("")
        r = self.run_install(b, "--move")
        self.assertRefused(r, 1, "daemon-reload failed with the new unit file", "previous unit file was put back")
        self.assertEqual(self.unit().read_text(), before)
        self.assertEqual(self.reloads()[-1], before)
        self.assertEqual(self.unit_folder(), [UNIT, UNIT + ".d"])

    def test_a_script_killed_during_the_reload_keeps_the_new_unit_and_leaves_no_copy(self):
        # the intent's "killed between the write and the check": the exit trap removes the copy, as today
        a, b = self.drop_in_pins_a_then_move_to_b()
        (self.home / "kill-at-reload").write_text("")
        r = self.run_install(b, "--move")
        self.assertEqual(r.returncode, -15, r.stderr)
        self.assertEqual(self.working_dir_line(), [f"WorkingDirectory={b}"])
        self.assertEqual(self.unit_folder(), [UNIT, UNIT + ".d"])
        self.assertFalse(self.restarted())

    def test_a_symlinked_unit_is_put_back_as_the_link(self):
        # AIM-18 review: a unit made by `systemctl --user link` comes back as the same link, its target untouched
        a = self.checkout(self.root / "a" / "agent-io-monitor")
        target = self.root / "linked" / UNIT
        target.parent.mkdir()
        target.write_text(f"[Service]\nWorkingDirectory={a}\n")
        self.unit().parent.mkdir(parents=True)
        self.unit().symlink_to(target)
        d = Path(str(self.unit()) + ".d")
        d.mkdir()
        (d / "override.conf").write_text(f"[Service]\nWorkingDirectory={a}\n")
        b = self.checkout(self.root / "b" / "agent-io-monitor")
        r = self.run_install(b, "--move")
        self.assertRefused(r, 1, "previous unit file was put back")
        self.assertTrue(self.unit().is_symlink())
        self.assertEqual(os.readlink(self.unit()), str(target))
        self.assertEqual(target.read_text(), f"[Service]\nWorkingDirectory={a}\n")
        self.assertEqual(self.unit_folder(), [UNIT, UNIT + ".d"])

    def test_no_folder_named_after_the_reload_puts_the_previous_unit_back(self):
        # AIM-18: the previous unit file comes back byte for byte, mode included, and is loaded again
        c = self.checkout(self.root / "a" / "agent-io-monitor")
        before = f"[Service]\nWorkingDirectory={c}\n# hand-made\n"
        self.write_unit(before)
        self.unit().chmod(0o640)
        (self.home / "show-after-reload").write_text("WorkingDirectory=\n")
        self.assertRefused(self.run_install(c), 1, "names no folder", "previous unit file was put back")
        self.assertEqual(self.unit().read_text(), before)
        self.assertEqual(stat.S_IMODE(self.unit().stat().st_mode), 0o640)
        self.assertEqual(self.reloads()[-1], before)
        self.assertEqual(self.unit_folder(), [UNIT])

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
        for i, name in enumerate(("ends in space ", "ends in tab\t", "back\\slash", "new\nline")):
            with self.subTest(name=name):
                home = self.root / f"home-{i}"  # AIM-18: each subtest alone shows whether its name is refused
                home.mkdir()
                c = self.checkout(self.root / name / "x")
                c2 = c.parent  # the checkout folder itself carries the name
                for p in c.iterdir():
                    p.rename(c2 / p.name)
                c.rmdir()
                r = self.run_install(c2, home=home)
                self.assertRefused(r, 2, "folder name", home=home)
                self.assertFalse(self.unit(home).exists())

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
