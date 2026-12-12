#!/bin/bash
set -euo pipefail

admin=$(cat /run/secrets/qdrant_admin)
reader=$(cat /run/secrets/qdrant_reader)
[[ $admin =~ ^[0-9a-f]{64}$ && $reader =~ ^[0-9a-f]{64}$ && $admin != "$reader" ]]
export QDRANT__SERVICE__API_KEY="$admin" QDRANT__SERVICE__READ_ONLY_API_KEY="$reader"

chown 1000:1000 /qdrant/storage /qdrant/snapshots
if [[ ! -L .qdrant-initialized ]]; then
    ln -s /qdrant/storage/.qdrant-initialized .qdrant-initialized
fi
exec setpriv --reuid=1000 --regid=1000 --clear-groups ./qdrant
