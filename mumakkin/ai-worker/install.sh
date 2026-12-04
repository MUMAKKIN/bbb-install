#!/usr/bin/env bash
# Installs (or updates) the meetings AI worker on the meetings server (decisions 938-940). autodeploy.sh runs it when
# anything in mumakkin/ai-worker/ changes on GitHub; it is safe to run again.
# The two private values are put on the server by the manager himself, never through GitHub:
#   /etc/mumakkin/ai-worker.key   the device key the platform shows once when «خادم الاجتماعات» is registered
#   /etc/mumakkin/ai-worker.env   HF_TOKEN=… (Hugging Face, for the speaker and Cohere models the lab measured)
# Until the key is there the service waits and tries again.
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)"
D=/var/lib/mumakkin-ai
U=mumakkin-ai
set -a; . "$SRC/worker.env"; set +a

id "$U" >/dev/null 2>&1 || useradd --system --home-dir "$D" --shell /usr/sbin/nologin "$U"
mkdir -p "$D" /etc/mumakkin
DEBIAN_FRONTEND=noninteractive apt-get install -y -q python3-venv ffmpeg >/dev/null
cp "$SRC/worker.py" "$SRC/measure.py" "$D/"
[ -x "$D/.venv/bin/python" ] || python3 -m venv "$D/.venv"
"$D/.venv/bin/pip" install -q --upgrade pip
"$D/.venv/bin/pip" install -q --extra-index-url https://download.pytorch.org/whl/cpu -r "$SRC/requirements.txt"

# the meetings server's own API, for «is a meeting running?»: it stays on this server, readable by the worker only
SECRET_OUT="$(bbb-conf --secret)"
URL="$(awk '/URL:/ {print $2}' <<<"$SECRET_OUT")"
SEC="$(awk '/Secret:/ {print $2}' <<<"$SECRET_OUT")"
( umask 077; printf 'BBB_URL=%s\nBBB_SECRET=%s\n' "$URL" "$SEC" > /etc/mumakkin/bbb-api.env )
chown "$U" /etc/mumakkin/bbb-api.env
for f in /etc/mumakkin/ai-worker.key /etc/mumakkin/ai-worker.env; do
  [ -e "$f" ] && { chown "$U" "$f"; chmod 600 "$f"; }
done
chown -R "$U" "$D"

cat > /etc/systemd/system/mumakkin-ai-worker.service <<UNIT
# MUMAKKIN meetings AI worker (mumakkin/ai-worker/install.sh; values from worker.env)
[Unit]
Description=MUMAKKIN meetings AI worker
After=network-online.target
Wants=network-online.target

[Service]
User=$U
WorkingDirectory=$D
Environment=LAB_WORKER_URL=$AI_WORKER_URL
Environment=AI_WORKER_KEY_FILE=/etc/mumakkin/ai-worker.key
Environment=BBB_API_FILE=/etc/mumakkin/bbb-api.env
Environment=AI_WORKER_BUSY_WAIT_S=$AI_WORKER_BUSY_WAIT_S
Environment=PYTHONUNBUFFERED=1
EnvironmentFile=-/etc/mumakkin/ai-worker.env
ExecStart=$D/.venv/bin/python $D/worker.py
Restart=always
RestartSec=120
Nice=$AI_WORKER_NICE
CPUQuota=$AI_WORKER_CPU_QUOTA
MemoryMax=$AI_WORKER_MEMORY_MAX
NoNewPrivileges=true
ProtectSystem=strict
ReadWritePaths=$D
PrivateTmp=true

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable mumakkin-ai-worker >/dev/null 2>&1
systemctl restart mumakkin-ai-worker
if [ -s /etc/mumakkin/ai-worker.key ]; then
  echo "ai-worker: running ($(systemctl is-active mumakkin-ai-worker))"
else
  echo "ai-worker: installed; waiting for /etc/mumakkin/ai-worker.key"
fi
