#!/usr/bin/env bash
# Check, commit, deploy to Home Assistant, push.  Usage: ./ship.sh ["message"]
# Deploys the repo TO Home Assistant. Edited in Home Assistant? Use ./save.sh.
set -euo pipefail
cd "$(dirname "$0")"

# Where Home Assistant's Samba shares are mounted: macOS first, then the
# Windows drive letters Z: (addon_configs) and Y: (config) as seen by Git Bash.
pick() { for d in "$@"; do [ -d "$d" ] && { echo "$d"; return; }; done; echo "$1"; }
AD="${AD:-$(pick /Volumes/addon_configs/a0d7b954_appdaemon/apps /z/a0d7b954_appdaemon/apps)}"
HA="${HA:-$(pick /Volumes/config/packages /y/packages)}"

# Copy every .py and .yaml under $1 to the same relative path under $2.
# Never copies secrets.yaml, caches or the parked _disabled folder.
copy_tree() {
  (cd "$1" && find . -type f \( -name '*.py' -o -name '*.yaml' \) \
      -not -path '*/_disabled/*' -not -path '*/__pycache__/*' \
      -not -name 'secrets.yaml') |
  while IFS= read -r f; do
    mkdir -p "$2/$(dirname "$f")"
    cp "$1/$f" "$2/$f"
  done
}

# Find a Python that actually runs. On Windows, "python3" can be a Microsoft
# Store stub that only prints an install hint, so test each candidate.
PY=""
for c in python3 python py; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c "import sys" >/dev/null 2>&1; then
    PY="$c"; break
  fi
done

# 1. syntax check
if [ -z "$PY" ]; then
  echo "Python not found - skipping the syntax check." >&2
else
  while IFS= read -r f; do
    "$PY" -m py_compile "$f" || { echo "Syntax error in $f - nothing shipped." >&2; exit 1; }
  done < <(find appdaemon -name '*.py' -not -path '*/__pycache__/*')
fi

# 2. stage, then refuse anything that looks like a credential
git add -A
if git diff --cached -U0 | grep -E '^\+' \
   | grep -Eq 'eyJ[A-Za-z0-9_-]{20,}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'; then
  echo "Something that looks like a token or API key is staged - nothing shipped." >&2
  echo "Move it to secrets.yaml and use !secret." >&2
  git reset -q
  exit 1
fi

# 3. commit
if git diff --cached --quiet; then
  echo "Nothing new to commit."
else
  msg="${1:-}"
  if [ -z "$msg" ] && command -v claude >/dev/null; then
    msg=$(git diff --cached | claude -p \
      "Write one Conventional Commits message for this diff, e.g. 'feat(lighting): add Afterglow mode'. Imperative, under 70 characters. Output only the message." \
      | head -n 1) || msg=""
  fi
  [ -n "$msg" ] || read -r -p "Commit message: " msg
  git commit -q -m "$msg"
  echo "Committed: ${msg%%$'\n'*}"
fi

# 4. deploy, if the Samba shares are mounted
if [ -d "$AD" ] && [ -d "$HA" ]; then
  copy_tree appdaemon/apps "$AD"
  copy_tree homeassistant/packages "$HA"
  echo "Deployed to Home Assistant."
else
  echo "Shares not mounted - skipped deploy."
fi

git push -q && echo "Pushed."
