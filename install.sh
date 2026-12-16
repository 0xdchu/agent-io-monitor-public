#!/usr/bin/env bash
# Install agent-io-monitor as a systemd user service that runs this checkout.
set -euo pipefail
repo="$(cd "$(dirname "$0")" && pwd)"
expected="$HOME/work/0xdonniechu/agent-io-monitor"
if [ "$repo" != "$expected" ]; then
  echo "install.sh: the unit runs $expected; this checkout is $repo" >&2
  exit 2
fi
unit_dir="$HOME/.config/systemd/user"
mkdir -p "$unit_dir"
install -m 0644 "$repo/systemd/agent-io-monitor.service" "$unit_dir/agent-io-monitor.service"
systemctl --user daemon-reload
systemctl --user enable --now agent-io-monitor.service
systemctl --user restart agent-io-monitor.service
systemctl --user --no-pager status agent-io-monitor.service | head -5
