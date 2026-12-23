#!/usr/bin/env bash
# Install agent-io-monitor as a systemd user service that runs this checkout, wherever it is.
# Usage: ./install.sh [--move]
#   --move  the service already runs another folder (or that cannot be told): point it at this one instead.
set -euo pipefail

usage() { echo "usage: $0 [--move]" >&2; exit 2; }
move=0
case "${1-}" in
  "") ;;
  --move) move=1 ;;
  *) usage ;;
esac
[ $# -le 1 ] || usage

if [ "$(uname -s)" != "Linux" ]; then
  echo "install.sh: this is for Linux (systemd); on macOS run ./install-macos.sh" >&2
  exit 2
fi
repo="$(cd "$(dirname "$0")" && pwd -P)"
if [ ! -f "$repo/agent_io_monitor/__main__.py" ] || [ ! -f "$repo/systemd/agent-io-monitor.service" ]; then
  echo "install.sh: $repo is not an agent-io-monitor checkout" >&2
  exit 2
fi
# systemd reads one line per setting, drops spaces at the end of a value and expands % specifiers:
# refuse what it would misread, double every %.
if [[ "$repo" =~ [[:cntrl:]] || "$repo" == *\\* || "$repo" == *" " ]]; then
  echo "install.sh: the folder name has a control character, a backslash or a space at the end; move the checkout" >&2
  exit 2
fi
escaped="${repo//%/%%}"

service=agent-io-monitor.service
unit_dir="$HOME/.config/systemd/user"
unit="$unit_dir/$service"

# show_prop <output of systemctl show> <property>: the value, or nothing.
show_prop() { printf '%s\n' "$1" | sed -n "s/^$2=//p" | tail -n 1; }

# The folder the service runs, as systemd sees it (drop-ins, escapes and specifiers applied); its two markers
# undone: a leading "!" is systemd's spelling of the "-" (missing is fine) prefix, "~" alone is the home folder.
systemd_folder() {
  local dir
  dir="$(show_prop "$1" WorkingDirectory)"
  dir="${dir#!}"
  if [ "$dir" = "~" ]; then dir="$HOME"; fi
  printf '%s' "$dir"
}

refuse_unless_move() {
  [ "$move" -eq 1 ] && return 0
  echo "install.sh: $1" >&2
  echo "install.sh: to run $repo, use: $0 --move" >&2
  exit 1
}

if shown="$(systemctl --user show "$service" -p LoadState -p NeedDaemonReload -p WorkingDirectory 2>/dev/null)"; then
  load="$(show_prop "$shown" LoadState)"
else
  load="unknown"
fi
if [ "$load" = "loaded" ]; then
  current="$(systemd_folder "$shown")"
  if [ "$(show_prop "$shown" NeedDaemonReload)" = "yes" ]; then
    refuse_unless_move "cannot tell which folder the service runs: its unit changed on disk; run systemctl --user daemon-reload first"
  elif [ -z "$current" ]; then
    refuse_unless_move "cannot tell which folder the service runs: systemd names none"
  elif [ ! -d "$current" ]; then
    refuse_unless_move "the service already runs $current, which no longer exists"
  elif [ "$(realpath -- "$current")" != "$repo" ]; then
    refuse_unless_move "the service already runs $(realpath -- "$current")"
  fi
elif [ "$load" = "not-found" ] || [ "$load" = "unknown" ]; then
  if [ -e "$unit" ]; then
    refuse_unless_move "cannot tell which folder the service runs: systemd does not report the unit in $unit_dir"
  fi
else
  refuse_unless_move "cannot tell which folder the service runs: systemd says LoadState=$load"
fi

mkdir -p "$unit_dir"
tmp="$(mktemp "$unit_dir/.agent-io-monitor.service.XXXXXX")"
prev=""
trap 'rm -f "$tmp" ${prev:+"$prev"}' EXIT
while IFS= read -r line || [ -n "$line" ]; do
  if [ "$line" = "WorkingDirectory=@REPO@" ]; then
    printf 'WorkingDirectory=%s\n' "$escaped"
  else
    printf '%s\n' "$line"
  fi
done < "$repo/systemd/$service" > "$tmp"
grep -qxF "WorkingDirectory=$escaped" "$tmp" || { echo "install.sh: template has no WorkingDirectory=@REPO@ line" >&2; exit 2; }
chmod 0644 "$tmp"
# Keep the unit file being replaced, so a failed check after the reload can put it back (AIM-18);
# a symlinked unit (systemctl --user link) is kept as the link.
if [ -e "$unit" ] || [ -L "$unit" ]; then
  prev="$(mktemp "$unit_dir/.agent-io-monitor.service.prev.XXXXXX")"
  cp -P -p "$unit" "$prev"
fi
mv -f "$tmp" "$unit"

# undo_install <reason>: the unit file as it was before this run, loaded again; the service is not restarted.
# Each step reports its own failure and the next still runs: the copy is never lost, the reason always shown.
undo_install() {
  if [ -z "$prev" ]; then
    if rm -f "$unit"; then
      echo "install.sh: $1; the new unit file was removed and the service was not restarted" >&2
    else
      echo "install.sh: $1; the new unit file could not be removed and the service was not restarted" >&2
    fi
  elif mv -f "$prev" "$unit"; then
    prev=""
    echo "install.sh: $1; the previous unit file was put back and the service was not restarted" >&2
  else
    echo "install.sh: $1; the previous unit file could not be put back, it is kept in $prev; the service was not restarted" >&2
    prev=""  # not removed on exit
  fi
  systemctl --user daemon-reload || echo "install.sh: systemctl --user daemon-reload failed; run it again" >&2
}

if ! systemctl --user daemon-reload; then
  undo_install "systemctl --user daemon-reload failed with the new unit file"
  exit 1
fi
# A drop-in can still set another folder: check what systemd will run before the service is restarted.
after="$(systemd_folder "$(systemctl --user show "$service" -p WorkingDirectory)")"
if [ -z "$after" ]; then
  undo_install "after the reload systemd names no folder for the service"
  exit 1
elif [ ! -d "$after" ] || [ "$(realpath -- "$after")" != "$repo" ]; then
  dropins="$(show_prop "$(systemctl --user show "$service" -p DropInPaths)" DropInPaths)"
  undo_install "a drop-in still sets the folder to $after"
  echo "install.sh: drop-ins: $dropins" >&2
  exit 1
fi
if [ -n "$prev" ]; then rm -f "$prev"; prev=""; fi
trap - EXIT
systemctl --user enable --now "$service"
systemctl --user restart "$service"
systemctl --user --no-pager status "$service" | head -5
