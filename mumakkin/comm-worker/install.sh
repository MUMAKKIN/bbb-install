#!/usr/bin/env bash
# Installs (or updates) the communication server's sender (decisions 963, 964, 975-977); autodeploy.sh runs it when
# anything in mumakkin/comm-worker/ changes on GitHub. Safe to run again. Python standard library and openssl only.
# The private values are put on the server by the manager himself, never through GitHub (decision 972):
#   /etc/mumakkin/comm-worker.key   the worker key the platform shows once when the worker is registered
#   /etc/mumakkin/comm-worker.env   SMTP_*, EMAIL_FROM_ADDRESS, ROOT_DOMAIN, FCM_SERVICE_ACCOUNT_FILE,
#                                   GCAL_SERVICE_ACCOUNT_FILE, GCAL_IMPERSONATE, SOCIAL_SECRETS_FILE (paths in /etc/mumakkin/)
# Until the key is there the service waits and tries again.
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)"
D=/opt/mumakkin-comm
U=mumakkin-comm
set -a; . "$SRC/worker.env"; set +a

id "$U" >/dev/null 2>&1 || useradd --system --home-dir "$D" --shell /usr/sbin/nologin "$U"
mkdir -p "$D" /etc/mumakkin
command -v openssl >/dev/null || DEBIAN_FRONTEND=noninteractive apt-get install -y -q openssl >/dev/null
cp "$SRC"/comm_worker.py "$SRC"/notify_worker.py "$SRC"/push_worker.py "$SRC"/gcal_worker.py "$SRC"/social_worker.py "$D/"
chown -R root:"$U" "$D"; chmod 750 "$D"; chmod 640 "$D"/*.py
for f in /etc/mumakkin/comm-worker.key /etc/mumakkin/comm-worker.env /etc/mumakkin/firebase-sa.json \
         /etc/mumakkin/gcal-sa.json /etc/mumakkin/social.env; do
  [ -e "$f" ] && { chown root:"$U" "$f"; chmod 640 "$f"; }
done

cat > /etc/systemd/system/mumakkin-comm-worker.service <<UNIT
# MUMAKKIN communication worker (mumakkin/comm-worker/install.sh; values from worker.env)
[Unit]
Description=MUMAKKIN communication worker
After=network-online.target
Wants=network-online.target

[Service]
User=$U
WorkingDirectory=$D
Environment=COMM_WORKER_URL=$COMM_WORKER_URL
Environment=COMM_KINDS=$COMM_KINDS
Environment=COMM_WORKER_KEY_FILE=/etc/mumakkin/comm-worker.key
Environment=COMM_WORKER_ENV=/etc/mumakkin/comm-worker.env
Environment=PYTHONUNBUFFERED=1
ExecStart=/usr/bin/python3 $D/comm_worker.py
Restart=always
RestartSec=60
CPUQuota=$COMM_CPU_QUOTA
MemoryMax=$COMM_MEMORY_MAX
NoNewPrivileges=true
ProtectSystem=strict
PrivateTmp=true

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable mumakkin-comm-worker >/dev/null 2>&1
systemctl restart mumakkin-comm-worker
if [ -s /etc/mumakkin/comm-worker.key ]; then
  echo "comm-worker: running ($(systemctl is-active mumakkin-comm-worker))"
else
  echo "comm-worker: installed; waiting for /etc/mumakkin/comm-worker.key"
fi
