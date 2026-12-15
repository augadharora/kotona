#!/usr/bin/env bash
# Edited in Home Assistant? Copy the live files into this repo (keeping their
# folders), then commit and push via ship.sh.  Usage: ./save.sh ["message"]
set -euo pipefail
cd "$(dirname "$0")"

pick() { for d in "$@"; do [ -d "$d" ] && { echo "$d"; return; }; done; echo "$1"; }
AD="${AD:-$(pick /Volumes/addon_configs/a0d7b954_appdaemon/apps /z/a0d7b954_appdaemon/apps)}"
HA="${HA:-$(pick /Volumes/config/packages /y/packages)}"

[ -d "$AD" ] && [ -d "$HA" ] || {
  echo "Home Assistant drives not connected (Z: and Y:) - nothing copied." >&2; exit 1; }

copy_tree() {
  (cd "$1" && find . -type f \( -name '*.py' -o -name '*.yaml' \) \
      -not -path '*/_disabled/*' -not -path '*/__pycache__/*' \
      -not -name 'secrets.yaml') |
  while IFS= read -r f; do
    mkdir -p "$2/$(dirname "$f")"
    cp "$1/$f" "$2/$f"
  done
}

copy_tree "$AD" appdaemon/apps
copy_tree "$HA" homeassistant/packages
echo "Copied the live files from Home Assistant."

exec ./ship.sh "$@"
