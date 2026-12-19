#!/usr/bin/env bash
# Copy a published ReverbMinerManager build to a Windows host over SSH/SCP.
#
#   ./installer/deploy.sh <user@host> [publish-dir] [remote-dir]
#
# Everything host-specific is an argument; no host is baked in.
set -euo pipefail

TARGET="${1:?usage: deploy.sh <user@host> [publish-dir] [remote-dir]}"
PUBLISH_DIR="${2:-$(cd "$(dirname "$0")/.." && pwd)/ReverbMinerManager/bin/Release/net10.0-windows/win-x64/publish}"
REMOTE_DIR="${3:-C:/Tools/ReverbMinerManager}"

if [[ ! -d "$PUBLISH_DIR" ]]; then
    echo "publish directory not found: $PUBLISH_DIR" >&2
    exit 1
fi

echo "Deploying $PUBLISH_DIR -> $TARGET:$REMOTE_DIR"
scp -r "$PUBLISH_DIR/." "$TARGET:$REMOTE_DIR/"

echo "Done. Start it on the host with:"
echo "  \"$REMOTE_DIR/ReverbMinerManager.exe\" /tray"
