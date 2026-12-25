#!/usr/bin/env bash
# Copies the studio code (as it is on the laptop) and .env to the server, then restarts it.
# Run from the repo in Git Bash:  bash deploy/linux/push.sh            (code only)
#                                 bash deploy/linux/push.sh --data     (also copy data/: queue, history, videos)
# Server address and key come from deploy/linux/server.env (not in git).
set -euo pipefail
cd "$(dirname "$0")/../.."
source deploy/linux/server.env   # SERVER=ubuntu@1.2.3.4  KEY=~/.ssh/startup_daily_oracle
SSH="ssh -i $KEY -o BatchMode=yes -o StrictHostKeyChecking=accept-new"
REMOTE_DIR="startup-daily-studio"

echo "== code"
git ls-files -z | tar --null -T - -czf - | $SSH "$SERVER" "mkdir -p $REMOTE_DIR && tar -xzf - -C $REMOTE_DIR"
# Secrets travel separately and are never committed.
$SSH "$SERVER" "cat > $REMOTE_DIR/.env && chmod 600 $REMOTE_DIR/.env" < .env

if [ "${1:-}" = "--data" ]; then
  echo "== data (queue, history, rendered videos)"
  tar -czf - data | $SSH "$SERVER" "tar -xzf - -C $REMOTE_DIR"
fi

echo "== restart"
$SSH "$SERVER" "sudo systemctl restart startup-daily-api startup-daily-web 2>/dev/null || echo 'services not installed yet: run sudo bash deploy/linux/setup.sh on the server'"
