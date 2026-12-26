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
# The image is an unpacked root filesystem (FINDER_ROOTFS, default sim/rootfs)
# entered through native/sandbox.sh. --network none is mirrored by the empty
# network namespace the sandbox creates.
exec "$PWD/native/sandbox.sh" \
    --mount "type=bind,src=$root/boot,dst=/boot,readonly" \
    --mount "type=bind,src=$run/cache,dst=/home/ubuntu/celeste/Mods/Cache" \
    --mount "type=bind,src=$run,dst=/bridge" \
    --mount "type=bind,src=$root/modsettings-Everest.celeste,dst=/tmp/finder/Saves/modsettings-Everest.celeste,readonly" \
    "${args[@]}" -e FINDER_SOCKET_DIR=/bridge -e EVEREST_SAVEPATH=/tmp/finder -e EVEREST_HEADLESS=1 \
    -e "EVEREST_LOG_FILENAME=finder-worker-$lane.txt" \
    -- --sync-check-file "/boot/$stem.tas" --sync-check-result "/bridge/checks.json"
