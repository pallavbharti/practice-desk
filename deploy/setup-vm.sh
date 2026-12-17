#!/usr/bin/env bash
# Run on a fresh Ubuntu 22.04/24.04 VM (2 vCPU, 4 GB RAM), from the repository root.
#   bash deploy/setup-vm.sh desk.example.com
# The domain must already point at this machine and ports 80/443 must be open.
set -euo pipefail
DOMAIN=${1:?usage: setup-vm.sh <domain>}
command -v docker >/dev/null || curl -fsSL https://get.docker.com | sudo sh
if [ ! -f /swapfile ]; then                 # headroom for OCR peaks on 4 GB
  sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile
  echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
fi
if [ ! -f .env ]; then
  r() { openssl rand -hex 20; }
  sed -e "s/^DB_ADMIN_PASSWORD=.*/DB_ADMIN_PASSWORD=$(r)/" -e "s/^API_DB_PASSWORD=.*/API_DB_PASSWORD=$(r)/" \
      -e "s/^WORKER_DB_PASSWORD=.*/WORKER_DB_PASSWORD=$(r)/" -e "s/^DEMO_PASSWORD=.*/DEMO_PASSWORD=$(openssl rand -hex 8)/" \
      -e "s/^OPS_TOKEN=.*/OPS_TOKEN=$(r)/" -e "s/^COOKIE_SECURE=.*/COOKIE_SECURE=true/" -e "s/^SITE_ADDRESS=.*/SITE_ADDRESS=$DOMAIN/" .env.example > .env
  chmod 600 .env
fi
sudo docker compose --profile public up -d --build
echo "Waiting for the API..."
for _ in $(seq 60); do curl -fs localhost:8000/api/health >/dev/null && break; sleep 3; done
curl -fs localhost:8000/api/health
sudo docker compose exec -T -e DEMO_PASSWORD="$(grep ^DEMO_PASSWORD= .env | cut -d= -f2)" api python /srv/eval/seed_demo.py --base http://localhost:8000
echo "Live at https://$DOMAIN  (the demo password is in .env)"
