#!/usr/bin/env bash
# Run one isolated, headless game instance. No user save directory is mounted.
set -euo pipefail
cd "$(dirname "$0")/.."
root="$PWD/sim"
lane="${1:?lane}"; stem="${2:?boot id}"
[[ $lane =~ ^[0-9]+$ && $stem =~ ^[0-9a-f]{64}$ ]] || exit 2
run="$root/run/$lane"; mkdir -p "$run/cache"; chmod 700 "$run"; rm -f "$run/rpc"
args=()
for mod in CelesteTAS SpeedrunTool FinderBridge; do
  args+=(--mount "type=bind,src=$root/mods/$mod.zip,dst=/home/ubuntu/celeste/Mods/$mod.zip,readonly")
done
exec docker --host=unix:///var/run/docker.sock run --rm --network none --name "finder-native-${FINDER_INSTANCE:?}-$lane" \
    --mount "type=bind,src=$root/boot,dst=/boot,readonly" \
    --mount "type=bind,src=$run/cache,dst=/home/ubuntu/celeste/Mods/Cache" \
    --mount "type=bind,src=$run,dst=/bridge" \
    --mount "type=bind,src=$root/modsettings-Everest.celeste,dst=/tmp/finder/Saves/modsettings-Everest.celeste,readonly" \
    "${args[@]}" -e FINDER_SOCKET_DIR=/bridge -e EVEREST_SAVEPATH=/tmp/finder -e EVEREST_HEADLESS=1 \
    "${FINDER_IMAGE:-max480/everest@sha256:3555f76cd2a5549c1b80873269ba49032807a197cf4968068feac03ebf1417e3}" \
    --sync-check-file "/boot/$stem.tas" --sync-check-result "/bridge/checks.json"
