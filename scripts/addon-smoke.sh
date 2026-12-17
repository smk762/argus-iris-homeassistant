#!/usr/bin/env bash
# Start the add-on image and check it the way Home Assistant would use it: through the ingress port.
# Usage: scripts/addon-smoke.sh <add-on image> [docker platform]
set -euo pipefail

image=$1
platform=${2:-}
name=iris-addon-smoke-$$
volume=$name-data
gateway=$(docker network inspect bridge -f '{{(index .IPAM.Config 0).Gateway}}')

cleanup() {
  docker rm -f "$name" >/dev/null 2>&1 || true
  docker volume rm -f "$volume" >/dev/null 2>&1 || true
}
trap cleanup EXIT

fail() {
  echo "FAIL: $*" >&2
  docker logs "$name" 2>&1 | tail -30 >&2 || true
  exit 1
}

# The Supervisor's /data is root-owned and holds options.json before the add-on starts.
docker volume create "$volume" >/dev/null
docker run --rm ${platform:+--platform "$platform"} -v "$volume":/data --user root --entrypoint sh "$image" \
  -c 'echo "{\"admission\": \"enforce\"}" > /data/options.json'

docker run -d --name "$name" ${platform:+--platform "$platform"} -e IRIS_ADDON_INGRESS_PEERS="$gateway" \
  -v "$volume":/data -p 127.0.0.1::8099 -p 127.0.0.1::8120 "$image" >/dev/null
broker=http://$(docker port "$name" 8120/tcp | head -1)
ingress=http://$(docker port "$name" 8099/tcp | head -1)

for _ in $(seq 120); do
  curl -sf "$broker/health" >/dev/null && break
  sleep 1
done
health=$(curl -sf "$broker/health") || fail "the broker did not start"

expect() { # description, wanted, got
  [ "$2" = "$3" ] || fail "$1: wanted $2, got $3"
  echo "ok: $1"
}
code() { curl -s -o /dev/null -w '%{http_code}' "$@"; }
host=(-H "Host: homeassistant.local:8123")
origin=(-H "Origin: http://homeassistant.local:8123")

expect "the machine architecture" "${platform:-any}" "$([ -n "$platform" ] && echo "linux/$(docker exec "$name" uname -m | sed 's/x86_64/amd64/; s/aarch64/arm64/')" || echo any)"
expect "read surface 1.x" "1" "$(python3 -c 'import json,sys; print(json.load(sys.stdin)["wire"]["read_surface_version"].split(".")[0])' <<<"$health")"
expect "ingress mode" "True" "$(python3 -c 'import json,sys; print(json.load(sys.stdin).get("ingress"))' <<<"$health")"
expect "admission from the options" "admission" "$(python3 -c 'import json,sys; print(json.load(sys.stdin)["mode"])' <<<"$health")"
expect "tokens owned by the broker's user" "8120 8120" "$(docker exec "$name" stat -c '%u' /data/caller-token /data/operator-token | tr '\n' ' ' | sed 's/ $//')"
expect "the add-on has dropped root" "8120" "$(docker exec "$name" awk '/^Uid/ {print $2}' /proc/1/status)"
expect "the dashboard through ingress" "200" "$(code "${host[@]}" "$ingress/ui/")"
expect "a direct request without a token" "401" "$(code "$broker/auth/caller")"
expect "the caller token is added" "204" "$(code "${host[@]}" "$ingress/auth/caller")"
expect "a stale browser token is replaced" "204" "$(code "${host[@]}" -H 'Authorization: Bearer typed-last-week' "$ingress/auth/caller")"
expect "the operator token is added" "200" "$(code "${host[@]}" "$ingress/operator")"
expect "forgetting a node takes the operator token, which is added" "404" "$(code -X DELETE "${host[@]}" "${origin[@]}" "$ingress/nodes/nope")"
expect "a same-origin write reaches the broker" "404" "$(code -X POST "${host[@]}" "${origin[@]}" "$ingress/services/nope/warm")"
expect "a cross-site write is refused" "403" "$(code -X POST "${host[@]}" -H 'Origin: https://evil.example' "$ingress/services/nope/warm")"
expect "the event stream is relayed" "event: ready" "$(timeout 10 curl -sN "${host[@]}" "$ingress/events" | head -1 || true)"

docker rm -f "$name" >/dev/null
docker run -d --name "$name" ${platform:+--platform "$platform"} -v "$volume":/data -p 127.0.0.1::8099 "$image" >/dev/null
ingress=http://$(docker port "$name" 8099/tcp | head -1)
for _ in $(seq 120); do
  [ "$(code "$ingress/ui/")" != "000" ] && break
  sleep 1
done
expect "only the Supervisor's ingress peer is served" "403" "$(code "$ingress/ui/")"
echo "all checks passed"
