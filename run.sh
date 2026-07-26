#!/bin/bash
# Run the Tapo camera web viewer
# Usage: ./run.sh
# Requires TAPO_PASSWORD env var or .env file

set -e
cd "$(dirname "$0")"

# Load .env if it exists
if [ -f .env ]; then
    export $(grep -v '^#' .env | xargs)
fi

if [ -z "$TAPO_PASSWORD" ]; then
    echo "TAPO_PASSWORD not set. Either:"
    echo "  export TAPO_PASSWORD=yourpass && ./run.sh"
    echo "  or create .env from .env.example"
    exit 1
fi

echo "Starting Tapo Camera Viewer..."
echo "  Camera:  rtsp://ismaelgrive:***@${TAPO_IP:-192.168.100.63}:554/${TAPO_STREAM:-stream1}"
echo "  Viewer:  http://localhost:${PORT:-8080}"
echo ""

exec python3 server.py
