"""AIM-28: the drive's wear from SMART (`smartctl -j -H -A`), read without a password, never with a serial number."""
import json
import os
import plistlib
import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace

from agent_io_monitor import smart
from tests.helpers import temp_dir

SMARTCTL = "/usr/sbin/smartctl"
DEV = "/dev/nvme0n1"


def nvme_json(written=7_340_825, used=0, spare=100, spare_min=99, critical=0, passed=True, status=0, serial=True):
    d = {"smartctl": {"exit_status": status}, "device": {"name": DEV, "type": "nvme"},
         "smart_status": {"passed": passed},
         "nvme_smart_health_information_log": {"data_units_written": written, "percentage_used": used,
                                               "available_spare": spare, "available_spare_threshold": spare_min,
                                               "critical_warning": critical}}
    if serial:
        d["serial_number"] = "S4EVNX0SERIAL123"  # -H -A does not print it; the reader must not carry it on if it does
    return json.dumps(d)


def failed_json(status, text):
    return json.dumps({"smartctl": {"exit_status": status, "messages": [{"string": text, "severity": "error"}]}})


class FakeRun:
    """Answers each argv from a list of (stdout, returncode) or an exception, in order; records every call."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def __call__(self, cmd, **kw):
        self.calls.append((list(cmd), kw))
        a = self.answers.pop(0)
        if isinstance(a, BaseException):
            raise a
        out, rc = a
        return subprocess.CompletedProcess(cmd, rc, out, "")


def read(run, env=None, **kw):
    kw.setdefault("which", lambda n: SMARTCTL if n == "smartctl" else None)
    kw.setdefault("platform", "linux")
    kw.setdefault("user", "owner")
    kw.setdefault("owned_by_root", lambda p: True)
    return smart.read(env={"AIM_SMART_DEVICE": DEV} if env is None else env, run=run, **kw)


class ParseTest(unittest.TestCase):
    def test_nvme_figures(self):
        r = smart.parse(nvme_json(), DEV)
        self.assertIsInstance(r, smart.Reading)
        self.assertEqual((r.device, r.written, r.used_pct, r.spare_pct, r.spare_min_pct, r.critical, r.passed),
                         (DEV, 7_340_825 * 512_000, 0, 100, 99, 0, True))
        self.assertEqual(r.problems(), [])

    def test_no_serial_number_is_kept(self):
        r = smart.parse(nvme_json(), DEV)
        self.assertNotIn("SERIAL", repr(r))
        self.assertNotIn("SERIAL", smart.summary(r, None))

    def test_open_failure_is_unreadable_and_marked_for_sudo(self):
        r = smart.parse(failed_json(2, "Smartctl open device: /dev/nvme0n1 failed: Permission denied"), DEV)
        self.assertIsInstance(r, smart.Unreadable)
        self.assertTrue(r.open_failed)
        self.assertIn("Permission denied", r.why)

    def test_command_line_error_is_unreadable_without_sudo(self):
        r = smart.parse(failed_json(1, "disk9: Unable to detect device type"), DEV)
        self.assertIsInstance(r, smart.Unreadable)
        self.assertFalse(r.open_failed)
        self.assertEqual(r.why, "disk9: Unable to detect device type")  # bit 0 alone fails, with smartctl's reason

    def test_higher_exit_bits_still_read(self):  # Apple's SSD sets bit 2 under -a (its error log page fails)
        self.assertIsInstance(smart.parse(nvme_json(status=4), DEV), smart.Reading)

    def test_not_json_or_empty(self):
        for text in ("", "sudo: a password is required", "[]", json.dumps({"smartctl": {"exit_status": 0}})):
            with self.subTest(text=text):
                self.assertIsInstance(smart.parse(text, DEV), smart.Unreadable)

    def test_odd_field_types_are_ignored(self):
        d = json.loads(nvme_json())
        d["nvme_smart_health_information_log"].update(percentage_used="0", available_spare=True, critical_warning=-1)
        r = smart.parse(json.dumps(d), DEV)
        self.assertEqual((r.used_pct, r.spare_pct, r.critical), (None, None, None))
        self.assertEqual(r.written, 7_340_825 * 512_000)

    def test_a_drive_that_is_not_nvme_gives_its_health_verdict_only(self):
        r = smart.parse(json.dumps({"smartctl": {"exit_status": 0}, "smart_status": {"passed": True}}), "/dev/sda")
        self.assertIsInstance(r, smart.Reading)
        self.assertEqual((r.written, r.used_pct, r.passed), (None, None, True))


class ProblemsTest(unittest.TestCase):
    def test_each_flag_of_the_drive(self):
        self.assertEqual(smart.parse(nvme_json(critical=0x04), DEV).problems(), ["critical warning 0x04"])
        self.assertEqual(smart.parse(nvme_json(spare=9, spare_min=10), DEV).problems(),
                         ["available spare 9% is below the drive's threshold of 10%"])
        self.assertEqual(smart.parse(nvme_json(passed=False), DEV).problems(), ["health check failed"])

    def test_spare_at_its_threshold_is_no_problem(self):
        self.assertEqual(smart.parse(nvme_json(spare=10, spare_min=10), DEV).problems(), [])

    def test_wear_alone_is_no_problem(self):  # owner 2026-12-23: only the drive's own flags warn
        self.assertEqual(smart.parse(nvme_json(used=180), DEV).problems(), [])


class SummaryTest(unittest.TestCase):
    def test_terabytes_used_and_spare(self):
        r = smart.parse(nvme_json(), DEV)
        self.assertEqual(smart.summary(r, None), "3.8 TB written so far, 0% of its rated life used, spare 100%")

    def test_share_of_the_tbw_rating(self):
        r = smart.parse(nvme_json(written=1_171_875_000), DEV)  # 600 TB
        self.assertEqual(smart.summary(r, 600.0),
                         "600.0 TB written so far (100.0% of the 600 TBW rating), 0% of its rated life used, "
                         "spare 100%")

    def test_under_a_terabyte_in_gigabytes(self):
        r = smart.parse(nvme_json(written=80_000), DEV)  # 40.96 GB
        self.assertTrue(smart.summary(r, None).startswith("41 GB written so far"))

    def test_problems_are_named(self):
        r = smart.parse(nvme_json(critical=1), DEV)
        self.assertTrue(smart.summary(r, None).endswith("; the drive reports: critical warning 0x01"))

    def test_health_only(self):
        r = smart.parse(json.dumps({"smartctl": {"exit_status": 0}, "smart_status": {"passed": True}}), "/dev/sda")
        self.assertEqual(smart.summary(r, None), "health check passed (wear figures are read from NVMe drives only)")

    def test_a_failed_health_check_is_said_once(self):  # hard review 3, fix round: the filter held by no test
        r = smart.parse(json.dumps({"smartctl": {"exit_status": 8}, "smart_status": {"passed": False}}), "/dev/sda")
        self.assertEqual(smart.summary(r, None), "health check failed (wear figures are read from NVMe drives only)")

    def test_a_counter_past_128_bits_is_no_figure(self):  # it would overflow the float in summary and crash doctor
        r = smart.parse(nvme_json(written=10 ** 400), DEV)
        self.assertIsNone(r.written)
        self.assertEqual(smart.doctor_row(read_fn=lambda **kw: r, env={})[0], "OK")
        self.assertIsNotNone(smart.parse(nvme_json(written=2 ** 128 - 1), DEV).written)


class FindSmartctlTest(unittest.TestCase):
    def test_on_the_path(self):
        self.assertEqual(smart.find_smartctl(which=lambda n: "/x/smartctl", is_exe=lambda p: False), "/x/smartctl")

    def test_homebrew_when_the_path_has_none(self):  # the launchd agent's PATH has no /opt/homebrew/bin
        self.assertEqual(smart.find_smartctl(which=lambda n: None, is_exe=lambda p: p == "/opt/homebrew/bin/smartctl"),
                         "/opt/homebrew/bin/smartctl")

    def test_none(self):
        self.assertIsNone(smart.find_smartctl(which=lambda n: None, is_exe=lambda p: False))


class LinuxDeviceTest(unittest.TestCase):
    def setUp(self):
        self.sys = temp_dir(self) / "sys"
        (self.sys / "dev" / "block").mkdir(parents=True)

    def block(self, path, partition=False):
        d = self.sys / "devices" / path
        d.mkdir(parents=True)
        if partition:
            (d / "partition").write_text("2\n")
        return d

    def link(self, majmin, target):
        os.symlink(target, self.sys / "dev" / "block" / majmin)

    def dev(self, major, minor):
        return smart.linux_device(Path("/home/u"), sys_root=self.sys,
                                  stat=lambda p: SimpleNamespace(st_dev=os.makedev(major, minor)))

    def test_a_partition_gives_its_disk(self):
        # fake majors below 128 (real NVMe is 259 on Linux): macOS packs a dev_t major into 8 bits, and on Python 3.9
        # there a major of 128 or more turns the dev_t negative
        self.link("8:2", self.block("pci0/nvme/nvme0/nvme0n1/nvme0n1p2", partition=True))
        self.assertEqual(self.dev(8, 2), "/dev/nvme0n1")

    def test_a_whole_disk(self):
        self.link("8:16", self.block("pci0/ata1/block/sda"))
        self.assertEqual(self.dev(8, 16), "/dev/sda")

    def test_device_mapper_over_one_partition(self):  # LUKS or LVM on one drive
        part = self.block("pci0/nvme/nvme0/nvme0n1/nvme0n1p3", partition=True)
        dm = self.block("virtual/block/dm-0")
        (dm / "slaves").mkdir()
        os.symlink(part, dm / "slaves" / "nvme0n1p3")
        self.link("9:0", dm)
        self.assertEqual(self.dev(9, 0), "/dev/nvme0n1")

    def test_device_mapper_over_two_drives_is_unknown(self):
        dm = self.block("virtual/block/dm-1")
        (dm / "slaves").mkdir()
        for name in ("sda", "sdb"):
            os.symlink(self.block(f"pci0/{name}"), dm / "slaves" / name)
        self.link("9:1", dm)
        self.assertIsNone(self.dev(9, 1))

    def test_no_real_device_is_unknown(self):  # btrfs subvolumes, tmpfs, overlay: major 0
        self.assertIsNone(self.dev(0, 45))

    def test_a_missing_entry_is_unknown(self):
        self.assertIsNone(self.dev(8, 9))

    def test_an_odd_name_is_unknown(self):
        self.link("7:0", self.block("virtual/block/loop0"))
        self.assertIsNone(self.dev(7, 0))

    def test_a_name_that_only_starts_like_a_disk_is_unknown(self):
        self.link("7:1", self.block("virtual/block/sdcard-reader"))
        self.assertIsNone(self.dev(7, 1))


class MacDeviceTest(unittest.TestCase):
    def run_(self, info, rc=0):
        return FakeRun((plistlib.dumps(info), rc))

    def test_apfs_physical_store(self):
        run = self.run_({"DeviceIdentifier": "disk3s1s1", "ParentWholeDisk": "disk3",
                         "APFSPhysicalStores": [{"APFSPhysicalStore": "disk0s2"}]})
        self.assertEqual(smart.mac_device(run), "disk0")
        self.assertEqual(run.calls[0][0], ["/usr/sbin/diskutil", "info", "-plist", "/"])

    def test_not_apfs_uses_the_parent_disk(self):
        self.assertEqual(smart.mac_device(self.run_({"ParentWholeDisk": "disk4"})), "disk4")

    def test_failures_are_unknown(self):
        self.assertIsNone(smart.mac_device(self.run_({}, rc=1)))
        self.assertIsNone(smart.mac_device(FakeRun((b"not a plist", 0))))
        self.assertIsNone(smart.mac_device(FakeRun(OSError("no diskutil"))))
        self.assertIsNone(smart.mac_device(self.run_({"ParentWholeDisk": "-x"})))


class ReadTest(unittest.TestCase):
    def test_plain_read(self):
        run = FakeRun((nvme_json(), 0))
        self.assertIsInstance(read(run), smart.Reading)
        cmd, kw = run.calls[0]
        self.assertEqual(cmd, [SMARTCTL, "-j", "-H", "-A", DEV])
        self.assertEqual(kw.get("timeout"), 10)

    def test_open_failure_tries_sudo_without_a_password_once(self):
        run = FakeRun((failed_json(2, "Permission denied"), 2), (nvme_json(), 0))
        self.assertIsInstance(read(run), smart.Reading)
        self.assertEqual([c[0] for c in run.calls],
                         [[SMARTCTL, "-j", "-H", "-A", DEV], ["/usr/bin/sudo", "-n", "-k", SMARTCTL, "-j", "-H", "-A", DEV]])
        self.assertEqual(run.calls[1][1].get("timeout"), 10)

    def test_sudo_refused_gives_the_sudoers_line(self):
        run = FakeRun((failed_json(2, "Permission denied"), 2), ("", 1))
        r = read(run)
        self.assertIsInstance(r, smart.Unreadable)
        self.assertIn("Permission denied", r.why)
        self.assertIn(f"owner ALL=(root) NOPASSWD: {SMARTCTL} -j -H -A {DEV}", r.fix)
        self.assertIn("/etc/sudoers.d/agent-io-monitor", r.fix)

    def test_smartctl_failing_as_root_gives_its_reason_and_no_line(self):  # the line is there already
        r = read(FakeRun((failed_json(2, "Permission denied"), 2),
                         (failed_json(2, "Smartctl open device: /dev/nvme0n1 failed: No such device"), 2)))
        self.assertIsInstance(r, smart.Unreadable)
        self.assertTrue(r.why.startswith("as root: "), r.why)
        self.assertIsNone(r.fix)

    def test_a_sudo_that_times_out_still_gets_the_line(self):  # sudo can stall (host name lookup) before the check
        r = read(FakeRun((failed_json(2, "Permission denied"), 2), subprocess.TimeoutExpired("sudo", 10)))
        self.assertIsInstance(r, smart.Unreadable)
        self.assertEqual(r.why, "Permission denied; sudo did not answer within 10 s")
        self.assertIn("NOPASSWD", r.fix)

    def test_the_line_takes_the_user_name_from_user_name(self):
        from unittest import mock
        with mock.patch.object(smart, "user_name", return_value="<user>"):
            r = read(FakeRun((failed_json(2, "Permission denied"), 2), ("", 1)), user=None)
        self.assertIn("`<user> ALL=(root) NOPASSWD:", r.fix)

    def test_sudo_missing_gives_the_line_too(self):
        r = read(FakeRun((failed_json(2, "Permission denied"), 2), FileNotFoundError("sudo")))
        self.assertIsInstance(r, smart.Unreadable)
        self.assertIn("NOPASSWD", r.fix)

    def test_other_failures_do_not_try_sudo(self):
        run = FakeRun((failed_json(1, "Unable to detect device type"), 1))
        self.assertIsInstance(read(run), smart.Unreadable)
        self.assertEqual(len(run.calls), 1)

    def test_a_hung_smartctl(self):
        r = read(FakeRun(subprocess.TimeoutExpired(SMARTCTL, 10)))
        self.assertIsInstance(r, smart.Unreadable)
        self.assertIn("10 s", r.why)

    def test_smartctl_missing(self):
        r = read(FakeRun(), which=lambda n: None, is_exe=lambda p: False)
        self.assertIsInstance(r, smart.Unreadable)
        self.assertIn("smartmontools", r.fix)

    def test_device_unknown(self):
        r = read(FakeRun(), env={}, home=Path("/home/u"), sys_root=temp_dir(self),
                 stat=lambda p: SimpleNamespace(st_dev=os.makedev(0, 40)))
        self.assertIsInstance(r, smart.Unreadable)
        self.assertIn("AIM_SMART_DEVICE", r.fix)

    def test_a_device_that_looks_like_an_option_is_refused(self):
        run = FakeRun()
        r = read(run, env={"AIM_SMART_DEVICE": "-a"})
        self.assertIsInstance(r, smart.Unreadable)
        self.assertEqual(run.calls, [])

    def test_macos_finds_its_drive_through_diskutil(self):
        run = FakeRun((plistlib.dumps({"APFSPhysicalStores": [{"APFSPhysicalStore": "disk0s2"}]}), 0),
                      (nvme_json(), 0))
        r = read(run, env={}, platform="darwin")
        self.assertEqual(r.device, "disk0")
        self.assertEqual(run.calls[1][0], [SMARTCTL, "-j", "-H", "-A", "disk0"])


class SudoSafetyTest(unittest.TestCase):
    """Hard review 1, MAJOR 1: no sudo and no sudoers line unless only root could change what the line names."""
    DENIED = failed_json(2, "Smartctl open device: /dev/nvme0n1 failed: Permission denied")

    def test_a_permission_error_behind_a_warning_still_tries_sudo(self):  # hard review 3, fix round
        out = json.dumps({"smartctl": {"exit_status": 2, "messages": [
            {"string": "Warning: this drive is not in the smartctl database", "severity": "warning"},
            {"string": "Smartctl open device: /dev/nvme0n1 failed: Permission denied", "severity": "error"}]}})
        run = FakeRun((out, 2), (nvme_json(), 0))
        self.assertIsInstance(read(run), smart.Reading)
        self.assertEqual(run.calls[1][0][:3], ["/usr/bin/sudo", "-n", "-k"])

    def test_smart_data_refused_after_the_open_tries_sudo(self):  # a user in group disk: opened, log refused, exit 4
        run = FakeRun((failed_json(4, "Read NVMe SMART/Health Information failed: Permission denied"), 4),
                      (nvme_json(), 0))
        self.assertIsInstance(read(run), smart.Reading)
        self.assertEqual(len(run.calls), 2)

    def test_smart_data_refused_as_root_too_gives_its_reason_and_no_line(self):  # fix check of review 4: answered
        refused = failed_json(4, "Read NVMe SMART/Health Information failed: Permission denied")
        run = FakeRun((refused, 4), (refused, 4))
        r = read(run)
        self.assertEqual(len(run.calls), 2)
        self.assertEqual(r.why, "as root: Read NVMe SMART/Health Information failed: Permission denied")
        self.assertIsNone(r.fix)

    def test_no_smart_data_for_another_reason_gives_it_and_no_sudo(self):
        run = FakeRun((failed_json(4, "Read NVMe SMART/Health Information failed: Invalid Field in Command"), 4))
        r = read(run)
        self.assertEqual(len(run.calls), 1)
        self.assertEqual(r.why, "Read NVMe SMART/Health Information failed: Invalid Field in Command")
        self.assertIsNone(r.fix)

    def test_a_command_line_error_naming_a_permission_is_no_open_failure(self):  # exit bit 0 alone: root won't help
        run = FakeRun((failed_json(1, "/dev/nvme0n1: Unable to detect device type: Permission denied"), 1))
        r = read(run)
        self.assertEqual(len(run.calls), 1)
        self.assertIsNone(r.fix)

    def test_macos_never_tries_sudo(self):
        run = FakeRun((self.DENIED, 2))
        r = read(run, platform="darwin")
        self.assertIsInstance(r, smart.Unreadable)
        self.assertEqual(len(run.calls), 1)
        self.assertIsNone(r.fix)

    def test_an_open_failure_that_root_would_not_fix(self):  # a disk image: "Operation not supported by device"
        run = FakeRun((failed_json(2, "Smartctl open device: disk4 failed: Operation not supported by device"), 2))
        r = read(run, env={"AIM_SMART_DEVICE": "/dev/sdb"})
        self.assertEqual(len(run.calls), 1)
        self.assertIsNone(r.fix)

    def test_a_device_with_characters_sudoers_reads_is_refused(self):
        for dev in ("/dev/nvme*", "/dev/disk/by-path/pci-0000:01:00.0-nvme-1", "/dev/a b", "/dev/a,b",
                    "/dev/../tmp/x", "nvme0n1"):
            with self.subTest(dev=dev):
                run = FakeRun((self.DENIED, 2))
                r = read(run, env={"AIM_SMART_DEVICE": dev})
                self.assertEqual(len(run.calls), 1)
                self.assertNotIn("NOPASSWD", r.fix)
                self.assertIn("plain path", r.fix)

    def test_a_smartctl_a_user_could_replace_is_refused(self):
        run = FakeRun((self.DENIED, 2))
        # hard review 3 MAJOR: /dev passes, so only the smartctl check can refuse (it named /dev/... before)
        r = read(run, which=lambda n: "/home/u/.local/bin/smartctl", owned_by_root=lambda p: p == "/dev")
        self.assertEqual(len(run.calls), 1)
        self.assertNotIn("NOPASSWD", r.fix)
        self.assertIn("/home/u/.local/bin/smartctl can be changed by a user other than root", r.fix)

    def test_a_root_smartctl_in_a_folder_with_a_space_is_refused(self):  # sudoers would read "/opt/smart" alone
        run = FakeRun((self.DENIED, 2))
        r = read(run, which=lambda n: "/opt/smart tools/smartctl")
        self.assertEqual(len(run.calls), 1)
        self.assertNotIn("NOPASSWD", r.fix)

    def test_a_relative_smartctl_is_refused(self):
        # resolved by the current folder; realpath pinned to a plain root path so only the isabs check can refuse
        from unittest import mock
        run = FakeRun((self.DENIED, 2))
        with mock.patch.object(smart.os.path, "realpath", lambda p: "/usr/sbin/smartctl"):
            r = read(run, which=lambda n: "bin/smartctl")
        self.assertEqual(len(run.calls), 1)
        self.assertNotIn("NOPASSWD", r.fix)

    def test_root_only(self):
        def fake(owner_of, mode_of=None):
            mode_of = mode_of or {}
            def stat(p):
                p = str(p)
                if p not in owner_of:
                    raise FileNotFoundError(p)
                return SimpleNamespace(st_uid=owner_of[p], st_mode=mode_of.get(p, 0o40755))
            return stat
        root = {"/": 0, "/usr": 0, "/usr/sbin": 0, "/usr/sbin/smartctl": 0}
        self.assertTrue(smart.root_only("/usr/sbin/smartctl", stat=fake(root)))
        self.assertFalse(smart.root_only("/usr/sbin/smartctl", stat=fake(dict(root, **{"/usr/sbin/smartctl": 501}))))
        self.assertFalse(smart.root_only("/usr/sbin/smartctl", stat=fake(root, {"/usr/sbin": 0o40775})))
        self.assertFalse(smart.root_only("/usr/sbin/smartctl", stat=fake(root, {"/usr/sbin/smartctl": 0o100757})))
        self.assertFalse(smart.root_only("/usr/sbin/smartctl", stat=fake({"/": 0})))

    def test_root_only_checks_what_the_path_resolves_to(self):
        root = {"/": 0, "/usr": 0, "/usr/sbin": 0, "/usr/sbin/smartctl": 0, "/home": 0, "/home/u": 501,
                "/home/u/smartctl": 501}

        def stat(p):
            return SimpleNamespace(st_uid=root[str(p)], st_mode=0o40755)
        to_user = {"/usr/sbin/smartctl": "/home/u/smartctl"}.get
        self.assertFalse(smart.root_only("/usr/sbin/smartctl", stat=stat, realpath=lambda p: to_user(p, p)))
        self.assertTrue(smart.root_only("/usr/sbin/smartctl", stat=stat, realpath=lambda p: p))

    def test_a_users_symlink_to_a_root_smartctl_is_named_as_its_target(self):
        # hard review 1, fix check MAJOR: ~/.local/bin/smartctl -> /usr/sbin/smartctl; the line must name the target,
        # or the user could repoint the link and run anything as root. No owned_by_root stub: real files.
        target = os.path.realpath("/bin/ls")  # owned by root on macOS and Linux
        self.assertTrue(smart.root_only(target))
        link = temp_dir(self) / "smartctl"
        os.symlink(target, link)
        run = FakeRun((self.DENIED, 2), ("", 1))
        r = smart.read(env={"AIM_SMART_DEVICE": DEV}, run=run, which=lambda n: str(link), platform="linux",
                       user="owner", owned_by_root=lambda p: p == "/dev" or smart.root_only(p))
        self.assertEqual(run.calls[1][0], ["/usr/bin/sudo", "-n", "-k", target, "-j", "-H", "-A", DEV])
        self.assertIn(f"NOPASSWD: {target} -j -H -A {DEV}", r.fix)
        self.assertNotIn(str(link), r.fix)

    def test_a_drive_in_a_folder_a_user_can_change_is_refused(self):  # /dev/shm is world-writable
        run = FakeRun((self.DENIED, 2))
        r = read(run, env={"AIM_SMART_DEVICE": "/dev/shm/x"}, owned_by_root=lambda p: p != "/dev/shm")
        self.assertEqual(len(run.calls), 1)
        self.assertNotIn("NOPASSWD", r.fix)
        self.assertIn("/dev/shm", r.fix)

    def test_operation_not_permitted_also_tries_sudo(self):
        run = FakeRun((failed_json(2, "Smartctl open device: /dev/nvme0n1 failed: Operation not permitted"), 2),
                      (nvme_json(), 0))
        self.assertIsInstance(read(run), smart.Reading)
        self.assertEqual(run.calls[1][0][:3], ["/usr/bin/sudo", "-n", "-k"])

    def test_root_only_on_this_machine(self):
        self.assertTrue(smart.root_only("/bin/sh") or os.path.realpath("/bin/sh") != "/bin/sh")
        self.assertFalse(smart.root_only(__file__) if os.getuid() != 0 else False)

    def test_user_name(self):
        name = lambda n: (lambda uid: SimpleNamespace(pw_name=n))
        self.assertEqual(smart.user_name(name("owner"), uid=1), "owner")
        self.assertEqual(smart.user_name(name("0xname"), uid=1), "0xname")  # logins may start with a digit
        self.assertEqual(smart.user_name(name("Bob"), uid=1), "Bob")
        for odd in ("ALL", "BOB", "B0B_X", "a b", "a,b", "%admin", ""):  # all capitals: a sudoers alias
            with self.subTest(odd=odd):
                self.assertEqual(smart.user_name(name(odd), uid=1), "<user>")

        def missing(uid):
            raise KeyError(uid)
        self.assertEqual(smart.user_name(missing, uid=1), "<user>")


class BoundedRunTest(unittest.TestCase):
    """Hard review 1, MAJOR 2: the limit holds even when the child cannot be killed (one started by sudo)."""

    def test_output_and_exit_code(self):
        r = smart.bounded_run(["/bin/sh", "-c", "echo hi; exit 3"], text=True, timeout=10)
        self.assertEqual((r.stdout, r.returncode), ("hi\n", 3))

    def test_an_unkillable_child_does_not_hold_the_caller(self):
        import time
        from unittest import mock
        start = time.monotonic()
        with mock.patch.object(subprocess.Popen, "kill", side_effect=PermissionError("EPERM")), \
                self.assertRaises(subprocess.TimeoutExpired):
            smart.bounded_run(["/bin/sleep", "3"], text=True, timeout=0.3)
        self.assertLess(time.monotonic() - start, 2.0)

    def test_the_child_gets_no_stdin(self):  # never left waiting for the service's own stdin
        from unittest import mock
        with mock.patch.object(subprocess, "Popen", wraps=subprocess.Popen) as popen:
            smart.bounded_run(["/bin/sh", "-c", "exit 0"], timeout=10)
        self.assertIs(popen.call_args.kwargs["stdin"], subprocess.DEVNULL)
        self.assertIs(popen.call_args.kwargs["stderr"], subprocess.DEVNULL)  # sudo's refusal stays out of the log

    def test_every_runner_defaults_to_the_bounded_one(self):
        import inspect
        from unittest import mock
        self.assertIs(inspect.signature(smart.read).parameters["run"].default, smart.bounded_run)
        with mock.patch.object(smart, "bounded_run", side_effect=OSError("x")) as bounded:
            self.assertIsNone(smart.mac_device())
        bounded.assert_called_once()

    def test_read_reports_the_limit(self):
        def hung(args, **kw):
            raise subprocess.TimeoutExpired(args, kw.get("timeout"))
        r = read(hung)
        self.assertIn("did not answer within 10 s", r.why)


class LinesTest(unittest.TestCase):
    def setUp(self):
        self.reading = smart.parse(nvme_json(), DEV)
        self.unreadable = smart.Unreadable("smartctl not found", "install smartmontools")

    def test_alert_line(self):
        self.assertEqual(smart.alert_line(env={}, read_fn=lambda **kw: self.reading),
                         "Drive (SMART): 3.8 TB written so far, 0% of its rated life used, spare 100%.")
        self.assertIsNone(smart.alert_line(env={}, read_fn=lambda **kw: self.unreadable))

    def test_alert_line_with_the_tbw_rating(self):
        line = smart.alert_line(env={"AIM_SSD_TBW": "600"}, read_fn=lambda **kw: self.reading)
        self.assertIn("(0.6% of the 600 TBW rating)", line)

    def test_report_line(self):
        self.assertEqual(smart.report_line(env={}, read_fn=lambda **kw: self.reading),
                         "drive now: 3.8 TB written so far, 0% of its rated life used, spare 100%")
        self.assertEqual(smart.report_line(env={}, read_fn=lambda **kw: self.unreadable),
                         "drive now: not read (smartctl not found)")

    def test_doctor_row(self):
        self.assertEqual(smart.doctor_row(env={}, read_fn=lambda **kw: self.reading),
                         ("OK", "drive", f"{DEV}: 3.8 TB written so far, 0% of its rated life used, spare 100%"))
        self.assertEqual(smart.doctor_row(env={}, read_fn=lambda **kw: self.unreadable),
                         ("WARN", "drive", "smartctl not found: install smartmontools"))
        level, _, detail = smart.doctor_row(env={}, read_fn=lambda **kw: smart.parse(nvme_json(critical=2), DEV))
        self.assertEqual(level, "WARN")
        self.assertIn("critical warning 0x02", detail)

    def test_doctor_row_never_fails(self):
        def boom(**kw):
            raise RuntimeError("bug")
        self.assertEqual(smart.doctor_row(env={}, read_fn=boom)[0], "WARN")
        self.assertIsNone(smart.alert_line(env={}, read_fn=boom))


if __name__ == "__main__":
    unittest.main()
