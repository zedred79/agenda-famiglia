#!/usr/bin/env bash
# Aggiorna Agenda Famiglia sul server: backup del database, nuova immagine, riavvio.
set -euo pipefail
cd "$(dirname "$0")"

if docker compose ps --status running --services 2>/dev/null | grep -qx agenda; then
  echo "→ Backup del database"
  docker compose exec -T agenda python -m app.cli backup
fi

echo "→ Scarico l'immagine"
docker compose pull

echo "→ Riavvio (le migrazioni del database partono da sole)"
docker compose up -d

echo "→ Attendo che risponda"
for _ in $(seq 1 30); do
  status=$(docker inspect -f '{{.State.Health.Status}}' agenda-famiglia 2>/dev/null || echo "?")
  if [ "$status" = "healthy" ]; then
    echo "✓ Agenda Famiglia aggiornata e funzionante"
    docker image prune -f >/dev/null
    exit 0
  fi
  sleep 2
done
echo "✗ Il container non risulta sano: controlla con  docker compose logs --tail=50 agenda" >&2
exit 1
