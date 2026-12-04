#!/usr/bin/env bash
# Run ONCE on the meetings server. From then on the server follows github.com/MUMAKKIN/bbb-install by itself
# (autodeploy.sh every 2 minutes): every change to the server is a commit on GitHub, never a command typed on it.
#   curl -fsSL https://raw.githubusercontent.com/MUMAKKIN/bbb-install/<commit>/mumakkin/bootstrap.sh | sudo bash
set -euo pipefail
REPO=/opt/mumakkin-bbb
command -v git >/dev/null || apt-get install -y -q git
if [ ! -d "$REPO/.git" ]; then git clone -q https://github.com/MUMAKKIN/bbb-install.git "$REPO"; fi
cat > /etc/cron.d/mumakkin-bbb <<'CRON'
# MUMAKKIN: the meetings server follows github.com/MUMAKKIN/bbb-install (mumakkin/autodeploy.sh)
*/2 * * * * root bash /opt/mumakkin-bbb/mumakkin/autodeploy.sh
CRON
chmod 644 /etc/cron.d/mumakkin-bbb
echo "Following MUMAKKIN/bbb-install; first run now (log: /var/log/mumakkin-bbb-deploy.log)."
bash "$REPO/mumakkin/autodeploy.sh" || true
tail -n 25 /var/log/mumakkin-bbb-deploy.log
