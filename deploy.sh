#!/usr/bin/env bash
# Build the image on the Synology NAS from this machine's current checkout, and (re)start the container.
set -euo pipefail

CONTEXT="synology"

if ! docker context inspect "$CONTEXT" >/dev/null 2>&1; then
  echo "Docker context '$CONTEXT' not found. See README 'One-time setup' section to create it." >&2
  exit 1
fi

docker --context "$CONTEXT" compose build
docker --context "$CONTEXT" compose up -d
