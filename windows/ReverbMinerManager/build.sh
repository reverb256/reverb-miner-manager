#!/usr/bin/env bash
# Build script for ReverbMinerManager (WPF, win-x64)

set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUTPUT_DIR="$PROJECT_DIR/bin/Release/net10.0-windows/win-x64/publish"

echo "=== Building ReverbMinerManager ==="
cd "$PROJECT_DIR"

# Restore dependencies
dotnet restore

# Build and publish
dotnet publish -c Release -r win-x64 \
    --self-contained true \
    -p:PublishSingleFile=true \
    -p:PublishReadyToRun=true \
    -p:DebugType=None \
    -p:DebugSymbols=false

if [[ -f "$OUTPUT_DIR/ReverbMinerManager.exe" ]]; then
    SIZE=$(du -h "$OUTPUT_DIR/ReverbMinerManager.exe" | cut -f1)
    echo ""
    echo "=== BUILD SUCCESSFUL ==="
    echo "Output: $OUTPUT_DIR/ReverbMinerManager.exe ($SIZE)"
    echo ""
    echo "Install with:"
    echo "  installer/ReverbMinerManager.iss (Inno Setup 6)"
else
    echo "=== BUILD FAILED ==="
    exit 1
fi
