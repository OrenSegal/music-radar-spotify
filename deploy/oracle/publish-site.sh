#!/usr/bin/env bash
# Build the public site and force-push it to the gh-pages branch of SITE_REPO.
# Runs after each run-due; does nothing unless SITE_PUBLISH=git.
set -euo pipefail

[ "${SITE_PUBLISH:-}" = "git" ] || exit 0
: "${SITE_REPO:?set SITE_REPO, for example git@github.com:you/music-radar-spotify.git}"
KEY="${SITE_DEPLOY_KEY:-/etc/music-radar/deploy_key}"
DATA=/var/lib/music-radar

OUT="$(mktemp -d)"
trap 'rm -rf "$OUT"' EXIT
/opt/music-radar/.venv/bin/music-radar site --out "$OUT"
cd "$OUT"

# Skip the push when nothing changed since the last one.
sum="$(find . -type f -print0 | sort -z | xargs -0 sha256sum | sha256sum | cut -d' ' -f1)"
if [ -f "$DATA/site.sha256" ] && [ "$(cat "$DATA/site.sha256")" = "$sum" ]; then
  exit 0
fi

git init -q -b gh-pages
git add -A
git -c user.name="music-radar" -c user.email="music-radar@localhost" commit -q -m "Site update $(date -u '+%Y-%m-%d %H:%M') UTC"
GIT_SSH_COMMAND="ssh -i $KEY -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile=$DATA/.ssh/known_hosts" \
  git push -q -f "$SITE_REPO" gh-pages
echo "$sum" > "$DATA/site.sha256"
