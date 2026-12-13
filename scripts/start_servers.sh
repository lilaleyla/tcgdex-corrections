#!/usr/bin/env bash
# Startet den Release-Server (Port 3001) und den edge-Server (Port 3002)
# und wartet, bis beide antworten und Cardmarket-Preise geladen haben.
# Aufruf: start_servers.sh <base-image> <edge-image>
set -euo pipefail

BASE_IMAGE="$1"
EDGE_IMAGE="$2"

docker rm -f tcgdex-base tcgdex-edge >/dev/null 2>&1 || true
for spec in "tcgdex-base 3001 $BASE_IMAGE" "tcgdex-edge 3002 $EDGE_IMAGE"; do
  read -r name port image <<<"$spec"
  docker run -d --name "$name" -p "$port:3000" \
    -e MAX_WORKERS=2 -e TCGCSV_USER_AGENT=tcgdex-corrections \
    "$image" >/dev/null
done

wait_for() {
  local url="$1" what="$2" check="$3"
  for _ in $(seq 1 120); do
    if curl -sf "$url" | python3 -c "$check" 2>/dev/null; then
      echo "$what bereit"
      return 0
    fi
    sleep 5
  done
  echo "$what nicht bereit nach 10 Minuten" >&2
  docker logs --tail 50 tcgdex-base >&2 || true
  docker logs --tail 50 tcgdex-edge >&2 || true
  return 1
}

HAS_NAME='import json,sys; assert json.load(sys.stdin)["name"]'
HAS_PRICE='import json,sys; assert json.load(sys.stdin)["pricing"]["cardmarket"]["avg"] is not None'

wait_for http://localhost:3001/v2/en/cards/base1-4 "Release-Server" "$HAS_NAME"
wait_for http://localhost:3002/v2/en/cards/base1-4 "edge-Server" "$HAS_NAME"
# Die Preise lädt der Server erst nach dem Start nach.
wait_for http://localhost:3002/v2/en/cards/swsh12.5-060 "edge-Preise" "$HAS_PRICE"
