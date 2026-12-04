#!/usr/bin/env bash
# The meetings server follows this repository, like the platform's server follows its own (cron every 2 minutes,
# installed by bootstrap.sh). When main on GitHub has new commits it:
#   1. fast-forwards the server's checkout /opt/mumakkin-bbb (never merges or keeps local changes),
#   2. runs the installer again when bbb-install.sh or mumakkin/settings.env changed (it upgrades in place),
#   3. applies MUMAKKIN's settings (configure.sh) when they or the branding files changed,
#   4. installs or updates the meetings AI worker when mumakkin/ai-worker/ changed,
#   5. runs each new script in mumakkin/hooks/ once (a one-time change: a file named by date),
#   6. writes what it did to /var/log/mumakkin-bbb-deploy.log and the deployed commit to /var/lib/mumakkin-bbb/deployed.
# A failing step stops the run and leaves the deployed commit where it was, so the next run tries again.
set -uo pipefail
REPO=/opt/mumakkin-bbb; STATE=/var/lib/mumakkin-bbb; LOG=/var/log/mumakkin-bbb-deploy.log
mkdir -p "$STATE"; exec 9>/run/mumakkin-bbb-deploy.lock; flock -n 9 || exit 0
log() { echo "$(date '+%F %T') $*" >> "$LOG"; }
cd "$REPO" || { log "no checkout at $REPO"; exit 1; }
git fetch -q origin main || { log "fetch failed"; exit 1; }
NEW=$(git rev-parse origin/main); OLD=$(cat "$STATE/deployed" 2>/dev/null || true)
[ "$NEW" = "$OLD" ] && exit 0
git merge -q --ff-only origin/main || { log "cannot fast-forward to ${NEW:0:7}; local changes?"; exit 1; }
log "update ${OLD:0:7} -> ${NEW:0:7}"
changed() { [ -z "$OLD" ] && return 0; git diff --name-only "$OLD" "$NEW" | grep -qE "$1"; }

# the installer: when its file or our values change (on the very first run only if nothing is installed yet)
if { [ -n "$OLD" ] && changed '^(bbb-install\.sh|mumakkin/settings\.env)$'; } || { [ -z "$OLD" ] && ! command -v bbb-conf >/dev/null; }; then
  set -a; . mumakkin/settings.env; set +a
  # the certificate's contact: the address already registered with Let's Encrypt on this server
  CONTACT=$(grep -ho '"mailto:[^"]*"' /etc/letsencrypt/accounts/*/directory/*/regr.json 2>/dev/null | head -1 | sed 's/"mailto://; s/"//')
  [ -n "$CONTACT" ] || { log "installer: no certificate contact registered on this server"; exit 1; }
  log "installer: -v $BBB_VERSION -s $BBB_HOST $BBB_ARGS"
  # shellcheck disable=SC2086
  bash bbb-install.sh -v "$BBB_VERSION" -s "$BBB_HOST" -e "$CONTACT" $BBB_ARGS >> "$LOG" 2>&1 || { log "installer failed"; exit 1; }
fi
if changed '^mumakkin/(configure\.sh|branding/)'; then
  log "configure"
  bash mumakkin/configure.sh "$REPO" >> "$LOG" 2>&1 || { log "configure failed"; exit 1; }
fi
# the meetings AI worker (decisions 938-940): when its files or values change (on the very first run too)
if changed '^mumakkin/ai-worker/'; then
  log "ai-worker"
  bash mumakkin/ai-worker/install.sh >> "$LOG" 2>&1 || { log "ai-worker failed"; exit 1; }
fi
# the communication sender (decisions 963, 964, 975-977): when its files or values change (on the very first run too)
if changed '^mumakkin/comm-worker/'; then
  log "comm-worker"
  bash mumakkin/comm-worker/install.sh >> "$LOG" 2>&1 || { log "comm-worker failed"; exit 1; }
fi
for h in mumakkin/hooks/*.sh; do
  [ -e "$h" ] || continue
  grep -qxF "$h" "$STATE/hooks.done" 2>/dev/null && continue
  log "hook $h"
  bash "$h" >> "$LOG" 2>&1 || { log "hook $h failed"; exit 1; }
  echo "$h" >> "$STATE/hooks.done"
done
echo "$NEW" > "$STATE/deployed"
log "deployed ${NEW:0:7}"
