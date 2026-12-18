#!/bin/sh
# Copy the app's code from this Mac to the watch and restart it.
#
# Commits happen on the Mac only. The Mac is the source of truth, and the watch
# is just where the code runs. Never edit code on the watch.
#
# What gets copied: every file git knows about or would accept, as it is right
# now on the Mac: tracked files (with uncommitted edits) plus new files that
# .gitignore doesn't exclude, so a new file deploys before you've committed it.
# data/, venv/ and .git/ are never copied, and nothing is deleted on the watch.
#
# Usage: ./deploy.sh            copy + restart
#        ./deploy.sh --no-restart
set -eu
WATCH=sofialoby@tingywatch.local
cd "$(dirname "$0")"

# Code only: skip the Mac-only folder.
git ls-files --cached --others --exclude-standard | grep -v -E '^(data|venv|mac)/' \
  | tar -cf - -T - \
  | ssh "$WATCH" 'tar -xmf - -C ~/tingywatch'

# Keep the watch's git from drifting: point its HEAD at the Mac's commit
# without touching any files (--mixed rewrites git's bookkeeping only). Then
# `git status` on the watch shows exactly the edits not yet committed on the Mac.
# This only works once the commit is pushed to GitHub; if it isn't, skip it.
SHA=$(git rev-parse HEAD)
ssh "$WATCH" "cd ~/tingywatch && git fetch -q origin 2>/dev/null && git reset -q --mixed $SHA 2>/dev/null \
  && echo 'watch git: at $(git rev-parse --short HEAD)' \
  || echo 'watch git: commit not on GitHub yet (push, then deploy again to sync)'"

if [ "${1:-}" != "--no-restart" ]; then
  ssh "$WATCH" 'sudo -n /usr/bin/systemctl restart tingywatch && sleep 3 && systemctl is-active tingywatch'
fi
