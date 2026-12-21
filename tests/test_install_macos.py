"""install-macos.sh (AIM-23), run for real against a fake launchctl and a temporary home: never the live launchd."""
from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

from tests.helpers import temp_dir

REPO = Path(__file__).resolve().parent.parent
LABEL = "com.0xdchu.agent-io-monitor"
# A launchd that remembers whether the job is loaded, like the real one: bootstrap of a loaded job fails, a job may
# linger for a few prints after bootout (AIM_TEST_LINGER), and bootstrap may fail a few times (AIM_TEST_REFUSE).
FAKE_LAUNCHCTL = """#!/bin/sh
echo "$*" >> "$AIM_TEST_CALLS"
loaded="$AIM_TEST_CALLS.loaded"; linger="$AIM_TEST_CALLS.linger"; refuse="$AIM_TEST_CALLS.refuse"
disabled="$AIM_TEST_CALLS.disabled"
case "$1" in
  enable) [ -z "${AIM_TEST_ENABLE_FAILS:-}" ] || { echo "Could not enable service" >&2; exit 1; }
    rm -f "$disabled" ;;
  print)
    if [ -s "$linger" ]; then n=$(cat "$linger"); echo $((n - 1)) > "$linger"; [ "$n" -gt 1 ] || rm -f "$linger"
      printf '\\tstate = stopping\\n'; exit 0; fi
    [ -e "$loaded" ] || exit 113
    printf '\\tstate = running\\n\\tpid = 4242\\n\\tworking directory = x\\n' ;;
  bootout) [ -e "$loaded" ] || exit 113; rm -f "$loaded"
    [ -z "${AIM_TEST_LINGER:-}" ] || echo "$AIM_TEST_LINGER" > "$linger" ;;
  bootstrap)
    if [ -e "$loaded" ] || [ -s "$linger" ] || [ -e "$disabled" ]; then
      echo "Bootstrap failed: 5: Input/output error" >&2; exit 5; fi
    if [ -n "${AIM_TEST_REFUSE:-}" ]; then n=$(cat "$refuse" 2>/dev/null || echo 0)
      if [ "$n" -lt "$AIM_TEST_REFUSE" ]; then echo $((n + 1)) > "$refuse"
        echo "Bootstrap failed: 5: Input/output error" >&2; exit 5; fi; fi
    touch "$loaded" ;;
esac
exit 0
"""


@unittest.skipUnless(sys.platform == "darwin", "install-macos.sh is the launchd installer (macOS)")
class InstallMacTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(os.path.realpath(temp_dir(self)))
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.calls = self.tmp / "calls"
        self.launchctl = self.tmp / "launchctl"
        self.launchctl.write_text(FAKE_LAUNCHCTL)
        self.launchctl.chmod(0o755)
        self.plist = self.home / "Library" / "LaunchAgents" / f"{LABEL}.plist"
        self.app = self.home / "Library" / "Application Support" / "agent-io-monitor" / "app"

    def checkout(self, where: Path) -> Path:
        (where / "agent_io_monitor").mkdir(parents=True)
        for name in ("__main__.py", "darwin.py"):
            (where / "agent_io_monitor" / name).write_text(f"# {where}\n")
        (where / "agent_io_monitor" / "__pycache__").mkdir()
        (where / "agent_io_monitor" / "__pycache__" / "x.pyc").write_text("")
        (where / "senders").mkdir()
        (where / "senders" / "aim-desktop-send").write_text("#!/bin/sh\n")
        (where / "senders" / "aim-desktop-send").chmod(0o755)
        shutil.copy2(REPO / "install-macos.sh", where / "install-macos.sh")
        return where

    def run_install(self, checkout: Path, *args: str, cwd: Path | None = None, **extra: str) \
            -> subprocess.CompletedProcess:
        env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "AIM_LAUNCHCTL": str(self.launchctl),
               "AIM_PYTHON": sys.executable, "AIM_TEST_CALLS": str(self.calls), **extra}
        return subprocess.run([str(checkout / "install-macos.sh"), *args], capture_output=True, text=True, env=env,
                              timeout=30, cwd=cwd)

    def app_state(self) -> dict:
        """Every file of the app copy with its bytes: the code the live agent runs."""
        if not self.app.exists():
            return {}
        return {str(p.relative_to(self.app)): p.read_bytes() for p in sorted(self.app.rglob("*")) if p.is_file()}

    def assertRefused(self, r, before: dict, plist: bytes | None, calls: int):
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("--move", r.stderr)
        self.assertEqual(self.app_state(), before)  # the running agent's code is untouched
        self.assertEqual(self.plist.read_bytes() if self.plist.exists() else None, plist)
        self.assertEqual(len(self.calls_made()), calls)
        self.assertEqual(sorted(p.name for p in self.app.parent.iterdir()), ["app"])

    def calls_made(self) -> list[str]:
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def assertInstalled(self, r, checkout: Path):
        self.assertEqual(r.returncode, 0, r.stderr)
        data = plistlib.loads(self.plist.read_bytes())
        self.assertEqual(data["WorkingDirectory"], str(self.app))  # a copy: TCC keeps launchd out of ~/Documents
        self.assertEqual(data["EnvironmentVariables"]["AIM_CHECKOUT"], str(checkout))
        self.assertEqual((self.app / "agent_io_monitor" / "__main__.py").read_text(), f"# {checkout}\n")
        self.assertFalse((self.app / "agent_io_monitor" / "__pycache__").exists())
        self.assertTrue(os.access(self.app / "senders" / "aim-desktop-send", os.X_OK))
        self.assertEqual(sorted(p.name for p in self.app.parent.iterdir()), ["app"])  # no temporary folder left
        self.assertEqual(data["ProgramArguments"], [sys.executable, "-B", "-m", "agent_io_monitor", "run"])
        self.assertEqual((data["Label"], data["RunAtLoad"], data["KeepAlive"]), (LABEL, True, True))
        self.assertEqual(oct(self.plist.stat().st_mode & 0o777), "0o644")
        domain = f"gui/{os.getuid()}"
        calls = self.calls_made()
        last_enable = max(i for i, c in enumerate(calls) if c == f"enable {domain}/{LABEL}")
        tail = calls[last_enable + 1:]  # enable first, then bootstrap (retried), then print
        self.assertEqual(tail[-1], f"print {domain}/{LABEL}")
        self.assertTrue(tail[:-1] and set(tail[:-1]) == {f"bootstrap {domain} {self.plist}"}, tail)
        self.assertTrue(Path(f"{self.calls}.loaded").exists())
        self.assertIn("state = running", r.stdout)
        self.assertEqual(list(self.plist.parent.glob(".*")), [])  # no temporary file left

    def test_fresh_install_then_the_same_folder_again(self):
        c = self.checkout(self.tmp / "aim")
        self.assertInstalled(self.run_install(c), c)
        self.assertNotIn("bootout", "".join(self.calls_made()))  # nothing loaded yet: nothing to unload
        self.assertInstalled(self.run_install(c), c)
        self.assertIn(f"bootout gui/{os.getuid()}/{LABEL}", self.calls_made())

    def test_a_reinstall_waits_for_launchd_to_let_the_old_job_go_and_retries_bootstrap(self):
        # macOS 27.2: a bootstrap right after bootout failed with "5: Input/output error" and left no agent loaded
        c = self.checkout(self.tmp / "aim")
        self.assertInstalled(self.run_install(c), c)
        self.assertInstalled(self.run_install(c, AIM_TEST_LINGER="3"), c)
        self.assertInstalled(self.run_install(c, AIM_TEST_REFUSE="2"), c)
        Path(f"{self.calls}.refuse").unlink()
        r = self.run_install(c, AIM_TEST_REFUSE="9")
        self.assertEqual(r.returncode, 1)
        self.assertIn("launchd refused the agent", r.stderr)
        self.assertIn(f"launchctl bootstrap gui/{os.getuid()} {self.plist}", r.stderr)

    def test_another_folder_is_refused_without_move_and_the_plist_is_unchanged(self):
        a, b = self.checkout(self.tmp / "a"), self.checkout(self.tmp / "b")
        self.assertInstalled(self.run_install(a), a)
        before, app, calls = self.plist.read_bytes(), self.app_state(), len(self.calls_made())
        r = self.run_install(b)
        self.assertIn(f"already installed from {a}", r.stderr)
        self.assertRefused(r, app, before, calls)
        self.assertInstalled(self.run_install(b, "--move"), b)

    def test_a_folder_that_no_longer_exists_or_an_unreadable_plist_needs_move(self):
        a, b = self.checkout(self.tmp / "a"), self.checkout(self.tmp / "b")
        self.assertInstalled(self.run_install(a), a)
        shutil.rmtree(a)
        app, calls = self.app_state(), len(self.calls_made())
        r = self.run_install(b)
        self.assertIn("no longer exists", r.stderr)
        self.assertRefused(r, app, self.plist.read_bytes(), calls)
        self.plist.write_text("not a plist")
        r = self.run_install(b)
        self.assertIn("cannot be read", r.stderr)
        self.assertRefused(r, app, b"not a plist", calls)
        no_checkout = plistlib.dumps({"Label": LABEL, "WorkingDirectory": str(b)})  # by hand, or the first version
        self.plist.write_bytes(no_checkout)
        r = self.run_install(b)
        self.assertIn("cannot be read", r.stderr)
        self.assertRefused(r, app, no_checkout, calls)
        self.assertInstalled(self.run_install(b, "--move"), b)

    def test_a_loaded_agent_whose_plist_is_gone_or_an_empty_checkout_needs_move(self):
        a, b = self.checkout(self.tmp / "a"), self.checkout(self.tmp / "b")
        self.assertInstalled(self.run_install(a), a)
        app = self.app_state()
        self.plist.unlink()  # deleted by hand while the job stays loaded: what runs cannot be told
        calls = len(self.calls_made())
        r = self.run_install(b)
        self.assertIn("is loaded", r.stderr)
        self.assertRefused(r, app, None, calls + 1)  # one print, to ask launchd
        empty = plistlib.dumps({"Label": LABEL, "EnvironmentVariables": {"AIM_CHECKOUT": ""}})
        self.plist.write_bytes(empty)
        calls = len(self.calls_made())
        r = self.run_install(b)
        self.assertIn("cannot be read", r.stderr)
        self.assertRefused(r, app, empty, calls)
        self.assertInstalled(self.run_install(b, "--move"), b)

    def test_no_marker_or_relative_path_is_taken_for_this_checkout(self):
        # a checkout folder named like a marker ("loaded", "?") or like a relative path written in the plist, run
        # from its parent folder, must still be refused: only an absolute recorded checkout is resolved
        a = self.checkout(self.tmp / "a")
        self.assertInstalled(self.run_install(a), a)
        app = self.app_state()
        for name, plist in (("loaded", None), ("?", b"not a plist"), ("rel", None)):
            c = self.checkout(self.tmp / "parent" / name)
            if name == "rel":
                plist = plistlib.dumps({"Label": LABEL, "EnvironmentVariables": {"AIM_CHECKOUT": "rel"}})
            if plist is None:
                self.plist.unlink()
            else:
                self.plist.write_bytes(plist)
            calls = len(self.calls_made())
            r = self.run_install(c, cwd=c.parent)
            self.assertRefused(r, app, plist, calls + (1 if plist is None else 0))

    def test_a_symlinked_spelling_of_the_same_folder_is_the_same_folder(self):
        c = self.checkout(self.tmp / "real")
        self.assertInstalled(self.run_install(c), c)
        link = self.tmp / "link"
        link.symlink_to(c)
        data = plistlib.loads(self.plist.read_bytes())
        data["EnvironmentVariables"]["AIM_CHECKOUT"] = str(link)
        self.plist.write_bytes(plistlib.dumps(data))
        self.assertInstalled(self.run_install(c), c)

    def test_bad_arguments_and_not_a_checkout_exit_2_and_change_nothing(self):
        c = self.checkout(self.tmp / "aim")
        for args in (("--moev",), ("--move", "x")):
            r = self.run_install(c, *args)
            self.assertEqual(r.returncode, 2)
            self.assertIn("usage", r.stderr)
        (c / "agent_io_monitor" / "darwin.py").unlink()
        r = self.run_install(c)
        self.assertEqual(r.returncode, 2)
        self.assertIn("not an agent-io-monitor checkout", r.stderr)
        (c / "agent_io_monitor" / "darwin.py").write_text("")
        shutil.rmtree(c / "senders")
        r = self.run_install(c)
        self.assertEqual(r.returncode, 2)
        self.assertIn("not an agent-io-monitor checkout", r.stderr)
        self.assertFalse(self.plist.exists())
        self.assertFalse(self.app.exists())
        self.assertEqual(self.calls_made(), [])

    def test_a_checkout_in_documents_installs_and_the_agent_runs_outside_it(self):
        c = self.checkout(self.home / "Documents" / "aim")
        self.assertInstalled(self.run_install(c), c)
        self.assertFalse(str(self.app).startswith(str(self.home / "Documents")))

    def test_an_update_replaces_the_copy_whole(self):
        c = self.checkout(self.tmp / "aim")
        self.assertInstalled(self.run_install(c), c)
        (c / "agent_io_monitor" / "darwin.py").write_text("# new\n")
        (c / "agent_io_monitor" / "gone.py").write_text("")
        self.assertInstalled(self.run_install(c), c)
        (c / "agent_io_monitor" / "gone.py").unlink()
        self.assertInstalled(self.run_install(c), c)
        self.assertEqual((self.app / "agent_io_monitor" / "darwin.py").read_text(), "# new\n")
        self.assertFalse((self.app / "agent_io_monitor" / "gone.py").exists())

    def test_a_failed_step_leaves_the_running_code_in_place_and_no_temporary_file(self):
        c = self.checkout(self.tmp / "aim")
        self.assertInstalled(self.run_install(c), c)
        app, plist = self.app_state(), self.plist.read_bytes()
        (c / "agent_io_monitor" / "darwin.py").write_text("# newer\n")
        wrapper = self.tmp / "python"  # the copy is the call with 4 arguments, the plist the one with 9
        fakes = self.tmp / "fakes"
        fakes.mkdir()
        (fakes / "mv").write_text('#!/bin/sh\ncase "$1" in */.app.??????) case "$2" in */app) exit 1 ;; esac ;; esac\n'
                                  'exec /bin/mv "$@"\n')  # the new copy cannot be renamed into place
        (fakes / "mv").chmod(0o755)
        for fail_at in ("copy", "rename", "plist"):
            with self.subTest(fail_at=fail_at):
                n = {"copy": 4, "plist": 9}.get(fail_at, 0)
                wrapper.write_text(f'#!/bin/sh\n[ "$#" -eq {n} ] && exit 1\nexec "{sys.executable}" "$@"\n')
                wrapper.chmod(0o755)
                path = f"{fakes}:/usr/bin:/bin:/usr/sbin:/sbin" if fail_at == "rename" else "/usr/bin:/bin:/usr/sbin:/sbin"
                env = {"HOME": str(self.home), "PATH": path, "AIM_LAUNCHCTL": str(self.launchctl),
                       "AIM_PYTHON": str(wrapper), "AIM_TEST_CALLS": str(self.calls)}
                r = subprocess.run([str(c / "install-macos.sh")], capture_output=True, text=True, env=env, timeout=30)
                self.assertNotEqual(r.returncode, 0)
                self.assertEqual(self.app_state(), app)  # the old code runs on, matching the old plist
                self.assertEqual(self.plist.read_bytes(), plist)
                self.assertEqual(sorted(p.name for p in self.app.parent.iterdir()), ["app"])
                self.assertEqual(list(self.plist.parent.glob(".*")), [])

    def test_an_install_interrupted_between_the_two_renames_is_repaired(self):
        c = self.checkout(self.tmp / "aim")
        self.assertInstalled(self.run_install(c), c)
        self.app.rename(self.app.parent / ".app.old")  # as if stopped right after moving the old copy aside
        self.assertInstalled(self.run_install(c), c)

    def test_a_stale_old_copy_never_replaces_the_app_when_the_copy_fails(self):
        c = self.checkout(self.tmp / "aim")
        self.assertInstalled(self.run_install(c), c)
        app = self.app_state()
        stale = self.app.parent / ".app.old"  # left by an install killed after its plist was written
        shutil.copytree(self.app, stale)
        (stale / "agent_io_monitor" / "darwin.py").write_text("# stale\n")
        wrapper = self.tmp / "python"  # this install fails at the copy (the call with 4 arguments)
        wrapper.write_text(f'#!/bin/sh\n[ "$#" -eq 4 ] && exit 1\nexec "{sys.executable}" "$@"\n')
        wrapper.chmod(0o755)
        r = self.run_install(c, AIM_PYTHON=str(wrapper))
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.app_state(), app)  # the code the plist was written for
        self.assertEqual(sorted(p.name for p in self.app.parent.iterdir()), ["app"])

    def test_a_failed_enable_says_how_to_finish(self):
        c = self.checkout(self.tmp / "aim")
        self.assertInstalled(self.run_install(c), c)
        r = self.run_install(c, AIM_TEST_ENABLE_FAILS="1")
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"launchctl enable gui/{os.getuid()}/{LABEL}", r.stderr)
        self.assertIn(f"launchctl bootstrap gui/{os.getuid()} {self.plist}", r.stderr)

    def test_settings_added_to_the_plist_survive_a_reinstall_and_a_move(self):
        # an AIM_SEND added by hand must not be lost at the next update: alerts would silently go elsewhere
        a, b = self.checkout(self.tmp / "a"), self.checkout(self.tmp / "b")
        self.assertInstalled(self.run_install(a), a)
        data = plistlib.loads(self.plist.read_bytes())
        data["EnvironmentVariables"].update({"AIM_SEND": "/x/aim-tg-send", "AIM_SSD_TBW": "600"})
        self.plist.write_bytes(plistlib.dumps(data))
        for c, args in ((a, ()), (b, ("--move",))):
            self.assertInstalled(self.run_install(c, *args), c)
            self.assertEqual(plistlib.loads(self.plist.read_bytes())["EnvironmentVariables"],
                             {"AIM_CHECKOUT": str(c), "AIM_SEND": "/x/aim-tg-send", "AIM_SSD_TBW": "600"})

    def test_a_disabled_agent_is_enabled_before_bootstrap(self):
        c = self.checkout(self.tmp / "aim")
        Path(f"{self.calls}.disabled").write_text("")  # launchctl disable, some time before
        self.assertInstalled(self.run_install(c), c)

    def test_the_repaired_old_copy_is_what_a_failed_install_puts_back(self):
        c = self.checkout(self.tmp / "aim")
        self.assertInstalled(self.run_install(c), c)
        app = self.app_state()
        self.app.rename(self.app.parent / ".app.old")  # an earlier install stopped between its two renames
        (c / "agent_io_monitor" / "darwin.py").write_text("# newer\n")
        wrapper = self.tmp / "python"  # this install fails at the plist step (the call with 9 arguments)
        wrapper.write_text(f'#!/bin/sh\n[ "$#" -eq 9 ] && exit 1\nexec "{sys.executable}" "$@"\n')
        wrapper.chmod(0o755)
        r = self.run_install(c, AIM_PYTHON=str(wrapper))
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.app_state(), app)  # the copy that ran before both installs
        self.assertEqual(sorted(p.name for p in self.app.parent.iterdir()), ["app"])

    def test_a_failed_mktemp_leaves_no_temporary_folder(self):
        c = self.checkout(self.tmp / "aim")
        self.assertInstalled(self.run_install(c), c)
        app = self.app_state()
        fakes = self.tmp / "fakes"
        fakes.mkdir()
        (fakes / "mktemp").write_text('#!/bin/sh\ncase "$*" in *LaunchAgents*) exit 1 ;; esac\n'
                                      'exec /usr/bin/mktemp "$@"\n')
        (fakes / "mktemp").chmod(0o755)
        r = self.run_install(c, PATH=f"{fakes}:/usr/bin:/bin:/usr/sbin:/sbin")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.app_state(), app)
        self.assertEqual(sorted(p.name for p in self.app.parent.iterdir()), ["app"])

    def test_odd_folder_names_are_written_exactly(self):
        c = self.checkout(self.tmp / "a & <b> 100%h 'q' \"d\" ")
        self.assertInstalled(self.run_install(c), c)
        self.assertInstalled(self.run_install(c), c)


if __name__ == "__main__":
    unittest.main()
