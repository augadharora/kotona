#!/usr/bin/env bash
# Edited in Home Assistant? Copy the live files into this repo, then commit
# and push via ship.sh.  Usage: ./save.sh ["message"]
set -euo pipefail
cd "$(dirname "$0")"

pick() { for d in "$@"; do [ -d "$d" ] && { echo "$d"; return; }; done; echo "$1"; }
AD="${AD:-$(pick /Volumes/addon_configs/a0d7b954_appdaemon/apps /z/a0d7b954_appdaemon/apps)}"
HA="${HA:-$(pick /Volumes/config/packages /y/packages)}"

[ -d "$AD" ] && [ -d "$HA" ] || {
  echo "Home Assistant drives not connected (Z: and Y:) - nothing copied." >&2; exit 1; }

cp "$AD"/*.py "$AD"/apps.yaml appdaemon/apps/
cp "$HA"/*.yaml homeassistant/packages/
echo "Copied the live files from Home Assistant."

exec ./ship.sh "$@"
