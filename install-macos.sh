#!/bin/bash
# Install agent-io-monitor as a launchd user agent (macOS) for this checkout, wherever it is.
# The agent runs a copy of the checkout's code in ~/Library/Application Support/agent-io-monitor/app: macOS privacy
# protection keeps a background python3 out of Documents, Desktop, Downloads and iCloud Drive, where a checkout
# often is. Run it again after every update of the checkout.
# Usage: ./install-macos.sh [--move]
#   --move  the agent is already installed from another checkout (or that cannot be told): use this one instead.
# Environment for tests: AIM_LAUNCHCTL (launchctl to run), AIM_PYTHON (python3 the agent runs; /usr/bin/python3).
set -euo pipefail

usage() { echo "usage: $0 [--move]" >&2; exit 2; }
move=0
case "${1-}" in
  "") ;;
  --move) move=1 ;;
  *) usage ;;
esac
[ $# -le 1 ] || usage

if [ "$(uname -s)" != "Darwin" ]; then
  echo "install-macos.sh: this is for macOS; on Linux run ./install.sh" >&2
  exit 2
fi
repo="$(cd "$(dirname "$0")" && pwd -P)"
if [ ! -f "$repo/agent_io_monitor/__main__.py" ] || [ ! -f "$repo/agent_io_monitor/darwin.py" ] \
    || [ ! -d "$repo/senders" ]; then
  echo "install-macos.sh: $repo is not an agent-io-monitor checkout" >&2
  exit 2
fi
if [[ "$repo" =~ [[:cntrl:]] ]]; then  # a property list cannot hold most control characters
  echo "install-macos.sh: the folder name has a control character; move the checkout" >&2
  exit 2
fi

label=com.0xdchu.agent-io-monitor
launchctl="${AIM_LAUNCHCTL:-launchctl}"
python="${AIM_PYTHON:-/usr/bin/python3}"
agents_dir="$HOME/Library/LaunchAgents"
plist="$agents_dir/$label.plist"
logs="$HOME/Library/Logs/agent-io-monitor"
support="$HOME/Library/Application Support/agent-io-monitor"
app="$support/app"
domain="gui/$(id -u)"

# What is installed: none; unreadable (a plist without a readable checkout); loaded (the job is loaded but its plist
# is gone: what runs cannot be told); or recorded, with the checkout in $current. Only an absolute recorded path is
# resolved, never one relative to where this runs.
installed=none
current=""
if [ -e "$plist" ]; then
  if current="$(/usr/bin/plutil -extract EnvironmentVariables.AIM_CHECKOUT raw -o - "$plist" 2>/dev/null)" &&
      [ -n "$current" ]; then
    installed=recorded
  else
    installed=unreadable
  fi
elif "$launchctl" print "$domain/$label" >/dev/null 2>&1; then
  installed=loaded
fi
if [ "$installed" != none ]; then
  current_real=""
  if [ "$installed" = recorded ] && [ "${current#/}" != "$current" ]; then
    current_real="$(cd "$current" 2>/dev/null && pwd -P)" || current_real=""
  fi
  if [ "$current_real" != "$repo" ] && [ "$move" -ne 1 ]; then
    if [ "$installed" = unreadable ]; then
      echo "install-macos.sh: $plist exists, but the checkout it was installed from cannot be read." >&2
    elif [ "$installed" = loaded ]; then
      echo "install-macos.sh: $label is loaded, but $plist is gone: what it runs cannot be told." >&2
    else
      where="$current_real"
      [ -n "$where" ] || where="no longer exists"
      echo "install-macos.sh: the agent is already installed from $current ($where)," >&2
    fi
    echo "  not $repo. Run ./install-macos.sh --move to point it at this checkout." >&2
    exit 1
  fi
fi

mkdir -p "$agents_dir" "$logs" "$support"
if [ -e "$support/.app.old" ]; then  # left by an interrupted install: the copy that ran before it, unless app is there
  if [ -e "$app" ]; then rm -rf "$support/.app.old"; else mv "$support/.app.old" "$app"; fi
fi
# the code first, whole: a new folder renamed over the old one (the running agent keeps its loaded modules)
new=""
tmp=""
done=0
cleanup() {  # an early exit, before the plist is written: the old copy goes back, so code and plist still match
  rm -rf "$new" "$tmp"
  if [ "$done" -ne 1 ] && [ -e "$support/.app.old" ]; then
    rm -rf "$app"
    mv "$support/.app.old" "$app"
  fi
}
trap cleanup EXIT
new="$(mktemp -d "$support/.app.XXXXXX")"
tmp="$(mktemp "$agents_dir/.$label.XXXXXX")"
"$python" -I - "$repo" "$new" <<'EOF'
import shutil, sys
repo, new = sys.argv[1:]
skip = shutil.ignore_patterns("__pycache__", "*.pyc", ".*")
for part in ("agent_io_monitor", "senders"):
    shutil.copytree(f"{repo}/{part}", f"{new}/{part}", ignore=skip, symlinks=False)
EOF
chmod 755 "$new"
[ ! -e "$app" ] || mv "$app" "$support/.app.old"
mv "$new" "$app"
"$python" -I - "$tmp" "$repo" "$logs" "$label" "$python" "$app" "$plist" <<'EOF'
import plistlib, sys
path, repo, logs, label, python, app, old = sys.argv[1:]
env = {}
try:  # settings added to the installed plist (AIM_SEND, ...) are kept: an update must not move alerts elsewhere
    with open(old, "rb") as f:
        kept = plistlib.load(f).get("EnvironmentVariables")
    if isinstance(kept, dict):
        env = {str(k): str(v) for k, v in kept.items()}
except (OSError, ValueError, AttributeError, plistlib.InvalidFileException):
    pass
env["AIM_CHECKOUT"] = repo
plist = {
    "Label": label,
    "ProgramArguments": [python, "-B", "-m", "agent_io_monitor", "run"],
    "WorkingDirectory": app,
    "EnvironmentVariables": env,
    "RunAtLoad": True,
    "KeepAlive": True,
    "ThrottleInterval": 30,
    "Nice": 10,
    "ProcessType": "Background",
    "StandardOutPath": f"{logs}/agent-io-monitor.log",
    "StandardErrorPath": f"{logs}/agent-io-monitor.log",
}
with open(path, "wb") as f:
    plistlib.dump(plist, f)
EOF
chmod 644 "$tmp"
mv -f "$tmp" "$plist"
done=1
rm -rf "$support/.app.old"
trap - EXIT

# bootout returns before launchd has let the job go, and a bootstrap meanwhile fails (5: Input/output error):
# wait until it is gone (up to 10 s), then bootstrap, retried a few times
if "$launchctl" print "$domain/$label" >/dev/null 2>&1; then
  "$launchctl" bootout "$domain/$label" 2>/dev/null || true
  for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
    "$launchctl" print "$domain/$label" >/dev/null 2>&1 || break
    sleep 0.5
  done
fi
# first: a disabled job (launchctl disable) is refused by bootstrap
if ! "$launchctl" enable "$domain/$label"; then
  echo "install-macos.sh: launchctl enable failed; the plist is in place:" >&2
  echo "  launchctl enable $domain/$label && launchctl bootstrap $domain $plist" >&2
  exit 1
fi
tries=0
until "$launchctl" bootstrap "$domain" "$plist"; do
  tries=$((tries + 1))
  if [ "$tries" -ge 5 ]; then
    echo "install-macos.sh: launchd refused the agent; the plist is in place: launchctl bootstrap $domain $plist" >&2
    exit 1
  fi
  sleep 1
done
echo "installed: $plist runs a copy of $repo in $app (run ./install-macos.sh again after an update)"
"$launchctl" print "$domain/$label" | grep -E '^\s*(state|pid|working directory) =' || true
echo "log: $logs/agent-io-monitor.log"
