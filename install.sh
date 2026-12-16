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
trap 'rm -f "$tmp"' EXIT
while IFS= read -r line || [ -n "$line" ]; do
  if [ "$line" = "WorkingDirectory=@REPO@" ]; then
    printf 'WorkingDirectory=%s\n' "$escaped"
  else
    printf '%s\n' "$line"
  fi
done < "$repo/systemd/$service" > "$tmp"
grep -qxF "WorkingDirectory=$escaped" "$tmp" || { echo "install.sh: template has no WorkingDirectory=@REPO@ line" >&2; exit 2; }
chmod 0644 "$tmp"
mv -f "$tmp" "$unit"
trap - EXIT

systemctl --user daemon-reload
# A drop-in can still set another folder: check what systemd will run before the service is restarted.
after="$(systemd_folder "$(systemctl --user show "$service" -p WorkingDirectory)")"
if [ -z "$after" ]; then
  echo "install.sh: after the reload systemd names no folder for the service; it was not restarted" >&2
  exit 1
elif [ ! -d "$after" ] || [ "$(realpath -- "$after")" != "$repo" ]; then
  echo "install.sh: a drop-in still sets the folder to $after; the service was not restarted" >&2
  echo "install.sh: drop-ins: $(show_prop "$(systemctl --user show "$service" -p DropInPaths)" DropInPaths)" >&2
  exit 1
fi
systemctl --user enable --now "$service"
systemctl --user restart "$service"
systemctl --user --no-pager status "$service" | head -5
