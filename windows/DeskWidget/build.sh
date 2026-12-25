#!/usr/bin/env bash
# Build script for DeskWidget (WPF, win-x64)
set -euo pipefail
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUTPUT_DIR="$PROJECT_DIR/bin/Release/net10.0-windows/win-x64/publish"
cd "$PROJECT_DIR"
dotnet restore
dotnet publish -c Release -r win-x64 --self-contained true \
    -p:PublishSingleFile=true -p:PublishReadyToRun=true \
    -p:DebugType=None -p:DebugSymbols=false
if [[ -f "$OUTPUT_DIR/DeskWidget.exe" ]]; then
    echo "OK: $OUTPUT_DIR/DeskWidget.exe ($(du -h "$OUTPUT_DIR/DeskWidget.exe" | cut -f1))"
fi
