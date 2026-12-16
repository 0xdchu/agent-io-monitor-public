---
status: shipped (PR #16)   # draft → approved → planned → building → verified → shipped (PR #n)
---
# Installer: close the five gaps the AIM-16 review left
Plane AIM-17. Filed from the AIM-16 review (PASS, PR #15), owner rule: leftover MINORs go to a new ticket. Owner 2026-12-16: "intent AIM 17", and: sync the public copy only after these are fixed, in one commit. The parent intent is `2026-12-15-agent-write-monitor.md`; AIM-16 (install from any folder, `--move`) is in PR #15. The service, its thresholds and its logs do not change.

## Problem
`install.sh` decides whether the live service already runs another folder by reading the installed unit file itself. The AIM-16 review found five gaps:
1. **`%h` in a folder name.** A folder named like `100%hot` is written correctly, but read back wrongly, so a second install from the same folder stops with "already runs" another folder. The same read-back misreads an older unit written as `%h/…` when the home folder's path holds an `&`.
2. **A folder name that ends in a space or tab** is accepted, but systemd drops whitespace at the end of a value, so the service would run in another folder or not start.
3. **A hand-edited or overridden unit escapes the check.** Spaces around `=`, or a working folder set in a drop-in (`agent-io-monitor.service.d/`), are not seen, so the service can be pointed at another folder without `--move`.
4. **Symlinks on the old side.** The checkout's path has its symlinks resolved, the installed one does not. When `~/work` is a symlink, an old unit for the same folder is refused (safe, but wrong).
5. **No automated test** covers `install.sh`; the "already runs another folder" check has no regression test.

## Outcome
1. **The folder the service runs is read as systemd itself sees it**, whatever the unit file's spelling, `%` escapes or specifiers, drop-ins included.
   - Probes: a folder named with `%h` installs twice from the same folder without `--move`; an older unit written as `%h/…` for this checkout, with an `&` in the home folder's path, counts as the same folder; a unit with `WorkingDirectory = …` (spaces around `=`) and a drop-in that sets another folder are both seen, and install stops without `--move`.
2. **A folder whose path systemd would read differently is refused** with exit 2 and a message that names the reason: a path that ends in a space (new), and, as today, a control character (a tab included, at the end or anywhere) or a backslash anywhere.
   - The new rule is proven once on the real systemd of this machine with a throwaway unit, recorded in the plan's Result: a path ending in a space is read without it. (The `%` rule was proven in AIM-16.)
3. **Both sides are compared with symlinks resolved.** A checkout reached through a symlinked folder, with a unit written through the other spelling, counts as the same folder. When the folder the service runs no longer exists, it counts as another folder (exit 1, suggest `--move`).
4. **Automated tests run `install.sh`** in the unit suite without touching the live service, so local CI catches a regression. They cover: fresh install; same folder again; another folder with and without `--move` (unit byte-for-byte unchanged when refused); every refused folder name; bad arguments; not a checkout; the probes of Outcomes 1 and 3.
5. **Public copy.** After the merge, `0xdchu/agent-io-monitor-public` gets one new commit with the state of `main` (AIM-16 and AIM-17 together), at the ship step, after the same scan as AIM-14 (no token, chat id, Plane host, workspace or key, machine user name, folders of other projects or real email) (owner decision 2026-12-16).

## Constraints
- Bash, coreutils and `systemctl` only; no new dependency; Python 3 standard library for the tests.
- On this machine, `./install.sh` from the current checkout keeps working with no flag and leaves the service running the same folder.
- `install.sh` still never touches the live service before every check has passed.

## Coverage
- Who: the owner or anyone who clones the public copy; systemd (user manager); a temporary clone or worktree that must not take over the live service.
- Trigger: running `./install.sh` or `./install.sh --move` in a checkout.
- Main path: checks pass, the unit is written for this checkout, systemd reloads, enables and restarts the service.
- Branches and failures:
  - The service already runs another folder (by systemd's view, drop-ins included) and no `--move`: exit 1, both folders named, nothing changed.
  - The recorded folder no longer exists: treated as another folder.
  - No unit file installed yet: fresh install, no `--move` needed.
  - A unit file exists but systemd cannot say which folder it runs (the user manager is down, or it reports none): treated as another folder (exit 1 unless `--move`).
  - A folder name systemd would misread: exit 2, nothing changed.
  - Bad arguments or not a checkout: exit 2, nothing changed.
- Business rules: when the installer cannot tell which folder the service runs, it treats it as another folder (asks for `--move`), never repoints silently.
- Data and states: one file, `~/.config/systemd/user/agent-io-monitor.service`, mode 0644, written whole or not at all; drop-ins are read, never changed.
- Security and privacy: no secrets involved; the folder path is printed to the terminal only.
- UI states: command-line messages and exit codes: 0 installed (systemd status lines), 1 runs another folder (names both, suggests `--move`), 2 usage, not a checkout or a folder name that cannot be used (names the reason).
- Limits: the new tests add at most 3 s to the unit suite on this machine; `install.sh` itself runs in under 5 s apart from systemd's own restart.

Flow: not needed: three exits of one script, each a listed test case.
Usability: not needed: command-line script, messages and exit codes in Coverage.

## Out of scope
- Installing as a system-wide service or for another user.
- Choosing a different Python than `/usr/bin/python3`.
- Removing the service (`uninstall`).

## Open questions
None.
