#!/usr/bin/env bash
# One-time (and re-runnable) setup of the studio on an Ubuntu server, e.g. Oracle Cloud's
# free ARM server. Run on the server from the unpacked repo:  sudo bash deploy/linux/setup.sh
# The code and .env arrive via deploy/linux/push.sh from the laptop.
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")/../.." && pwd)"
APP_USER="${SUDO_USER:-ubuntu}"
export DEBIAN_FRONTEND=noninteractive

echo "== packages"
apt-get update -q
# The banner fonts (Arial Black, Impact) come from Microsoft's core fonts package.
echo "ttf-mscorefonts-installer msttcorefonts/accepted-mscorefonts-eula select true" | debconf-set-selections
apt-get install -y -q python3-venv python3-dev build-essential ffmpeg curl git ca-certificates \
    ttf-mscorefonts-installer fonts-dejavu-core debian-keyring debian-archive-keyring apt-transport-https
fc-cache -f >/dev/null

if ! command -v node >/dev/null || [ "$(node -p 'process.versions.node.split(".")[0]')" -lt 20 ]; then
  echo "== node 22"
  curl -fsSL https://deb.nodesource.com/setup_22.x | bash -
  apt-get install -y -q nodejs
fi

if ! command -v caddy >/dev/null; then
  echo "== caddy (HTTPS in front of the review page)"
  curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt > /etc/apt/sources.list.d/caddy-stable.list
  apt-get update -q && apt-get install -y -q caddy
fi

echo "== python environment"
sudo -u "$APP_USER" bash -c "cd '$APP_DIR' && python3 -m venv .venv && .venv/bin/pip install -q -U pip \
  && .venv/bin/pip install -q -r backend/requirements.txt"
# Whisper's small.en model, fetched once so the first run doesn't stall on it.
sudo -u "$APP_USER" "$APP_DIR/.venv/bin/python" -c "import whisper; whisper.load_model('small.en')" >/dev/null

echo "== web page"
sudo -u "$APP_USER" bash -c "cd '$APP_DIR/frontend' && npm ci --no-audit --no-fund && npm run build"

echo "== services"
cat > /etc/systemd/system/startup-daily-api.service <<EOF
[Unit]
Description=Startup Daily studio API (and the daily autopilot)
After=network-online.target

[Service]
User=$APP_USER
WorkingDirectory=$APP_DIR/backend
Environment=PYTHONUTF8=1
ExecStart=$APP_DIR/.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

cat > /etc/systemd/system/startup-daily-web.service <<EOF
[Unit]
Description=Startup Daily review page
After=startup-daily-api.service

[Service]
User=$APP_USER
WorkingDirectory=$APP_DIR/frontend
ExecStart=/usr/bin/npm run start
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now startup-daily-api startup-daily-web
systemctl restart startup-daily-api startup-daily-web

echo "== firewall (Oracle's Ubuntu image blocks 80/443 by default)"
for port in 80 443; do
  iptables -C INPUT -p tcp --dport $port -j ACCEPT 2>/dev/null || iptables -I INPUT 5 -p tcp --dport $port -j ACCEPT
done
command -v netfilter-persistent >/dev/null && netfilter-persistent save >/dev/null || true

echo "setup done. Next: deploy/linux/caddy.sh <hostname> to put HTTPS in front."
