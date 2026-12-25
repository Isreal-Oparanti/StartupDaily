#!/usr/bin/env bash
# Puts (or updates) the always-on review hub on the AWS server that also runs Postiz.
# Run from the repo in Git Bash:  bash deploy/linux/push-hub.sh
# The hub is light (no Whisper, no Node): the API serves the phone review page itself.
set -euo pipefail
cd "$(dirname "$0")/../.."

SERVER="${HUB_SERVER:-ubuntu@15.188.132.99}"
KEY="${HUB_KEY:-$HOME/Downloads/homing.pem}"
HOST="${HUB_HOST:-studio.15-188-132-99.sslip.io}"
PORT=8100
SSH="ssh -i $KEY -o BatchMode=yes $SERVER"
DIR=startup-daily-studio

echo "== code (backend, scripts, config)"
git ls-files -co --exclude-standard backend scripts config | grep -v '^backend/tests/' | tar -czf - -T - \
  | $SSH "mkdir -p $DIR && tar -xzf - -C $DIR"

echo "== settings: the laptop's .env with the hub's own role and address"
OVERRIDES="STUDIO_ROLE=hub
AUTOPILOT_ENABLED=false
PUBLIC_URL=https://$HOST
HUB_URL="
{ grep -v -E '^(STUDIO_ROLE|AUTOPILOT_ENABLED|PUBLIC_URL|HUB_URL)=' .env; echo; echo "$OVERRIDES"; } \
  | $SSH "cat > $DIR/.env && chmod 600 $DIR/.env"

echo "== python (no Whisper: the hub never transcribes)"
$SSH "cd $DIR && [ -d .venv ] || python3 -m venv .venv; grep -v -i whisper backend/requirements.txt > /tmp/hub-req.txt \
  && .venv/bin/pip install -q -r /tmp/hub-req.txt"

echo "== service"
$SSH "sudo tee /etc/systemd/system/startup-daily-hub.service >/dev/null" <<EOF
[Unit]
Description=Startup Daily review hub (review page, approvals, Postiz)
After=network-online.target

[Service]
User=ubuntu
WorkingDirectory=/home/ubuntu/$DIR/backend
Environment=PYTHONUTF8=1
ExecStart=/home/ubuntu/$DIR/.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port $PORT
Restart=always
RestartSec=5
MemoryMax=400M

[Install]
WantedBy=multi-user.target
EOF
$SSH "sudo systemctl daemon-reload && sudo systemctl enable --now startup-daily-hub && sudo systemctl restart startup-daily-hub"

echo "== https address"
$SSH "grep -q '^$HOST ' /etc/caddy/Caddyfile || { sudo cp /etc/caddy/Caddyfile /etc/caddy/Caddyfile.bak-\$(date +%Y%m%d%H%M) && printf '\n$HOST {\n\treverse_proxy 127.0.0.1:$PORT\n\trequest_body {\n\t\tmax_size 1GB\n\t}\n}\n' | sudo tee -a /etc/caddy/Caddyfile >/dev/null && sudo caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null && sudo systemctl reload caddy; }"

sleep 6
$SSH "curl -s -o /dev/null -w 'hub health: %{http_code}\n' http://127.0.0.1:$PORT/health"
echo "hub: https://$HOST/review"
