#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ -x sim/sdk/dotnet ]]; then export PATH="$PWD/sim/sdk:$PATH"; fi
export DOTNET_CLI_TELEMETRY_OPTOUT=1 DOTNET_NOLOGO=1
dotnet build native/bridge -c Release --nologo
mkdir -p sim/mods sim/dist
python3 - <<'PY'
from zipfile import ZipFile
from pathlib import Path
tmp = Path('sim/mods/FinderBridge.tmp')
with ZipFile(tmp, 'w') as z:
    z.write('native/bridge/everest.yaml','everest.yaml')
    z.write('native/bridge/bin/Release/net8.0/FinderBridge.dll','FinderBridge.dll')
tmp.replace('sim/mods/FinderBridge.zip')
PY
ln -sf ../../native/cli.py sim/dist/celeste-sim
