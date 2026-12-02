#!/usr/bin/env bash
# Pubblica l'immagine su Docker Hub: test, build, tag (versione + latest), push.
#   scripts/publish.sh            # versione = AAAA.MM.GG-<commit>
#   scripts/publish.sh 1.2.0      # versione scelta a mano
set -euo pipefail
cd "$(dirname "$0")/.."

IMAGE=zedred/agenda-famiglia
VERSION=${1:-$(date +%Y.%m.%d)-$(git rev-parse --short HEAD)}

if [ -n "$(git status --porcelain)" ]; then
  echo "✗ Ci sono modifiche non committate: fai prima il commit, così l'immagine corrisponde a un commit." >&2
  exit 1
fi

echo "→ Test"
.venv/bin/python -m pytest -q

echo "→ Build $IMAGE:$VERSION"
docker build --pull --build-arg APP_VERSION="$VERSION" -t "$IMAGE:$VERSION" -t "$IMAGE:latest" .

echo "→ Prova dell'immagine"
cid=$(docker run -d --rm -e SECRET_KEY=prova-pubblicazione -e BASE_URL=http://localhost \
      -e DATABASE_URL=sqlite:////tmp/prova.db -e SCHEDULER_ENABLED=false "$IMAGE:$VERSION")
trap 'docker stop "$cid" >/dev/null 2>&1 || true' EXIT
for _ in $(seq 1 30); do
  if docker exec "$cid" python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz').status == 200 else 1)" 2>/dev/null; then
    ok=1; break
  fi
  sleep 1
done
[ "${ok:-}" = 1 ] || { echo "✗ L'immagine non risponde su /healthz" >&2; docker logs "$cid" | tail -20; exit 1; }
docker stop "$cid" >/dev/null; trap - EXIT

echo "→ Push"
docker push "$IMAGE:$VERSION"
docker push "$IMAGE:latest"
echo "✓ Pubblicata $IMAGE:$VERSION (e :latest). Sul server: ./aggiorna.sh"
