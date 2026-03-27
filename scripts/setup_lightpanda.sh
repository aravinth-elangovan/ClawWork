#!/bin/bash
# ─────────────────────────────────────────────────────────────────────────────
# setup_lightpanda.sh
#
# Sets up Lightpanda headless browser on an EC2 Ubuntu instance for use with
# ClawWork's Reddit pain point discovery tool.
#
# Lightpanda: https://github.com/lightpanda-io/browser
# - 9x less memory than Chrome, 11x faster
# - Speaks Chrome DevTools Protocol (CDP)
# - Python connects via pyppeteer on ws://127.0.0.1:9222
#
# Usage:
#   chmod +x scripts/setup_lightpanda.sh
#   ./scripts/setup_lightpanda.sh
#
# After setup, start the browser server with:
#   ./scripts/start_lightpanda.sh
# ─────────────────────────────────────────────────────────────────────────────

set -e

LIGHTPANDA_VERSION="nightly"
INSTALL_DIR="$HOME/.local/bin"
BINARY_PATH="$INSTALL_DIR/lightpanda"
ARCH=$(uname -m)
OS=$(uname -s)

echo "=================================================="
echo " ClawWork — Lightpanda Browser Setup"
echo "=================================================="
echo " OS:   $OS"
echo " Arch: $ARCH"
echo ""

# ── 1. Determine download URL ──────────────────────────────────────────────

if [ "$OS" = "Linux" ] && [ "$ARCH" = "x86_64" ]; then
    DOWNLOAD_URL="https://github.com/lightpanda-io/browser/releases/download/${LIGHTPANDA_VERSION}/lightpanda-x86_64-linux"
elif [ "$OS" = "Darwin" ] && [ "$ARCH" = "arm64" ]; then
    DOWNLOAD_URL="https://github.com/lightpanda-io/browser/releases/download/${LIGHTPANDA_VERSION}/lightpanda-aarch64-macos"
else
    echo "ERROR: Unsupported platform: $OS $ARCH"
    echo "Supported: Linux x86_64, macOS arm64"
    echo "For other platforms, build from source: https://github.com/lightpanda-io/browser"
    exit 1
fi

# ── 2. Install Lightpanda binary ───────────────────────────────────────────

mkdir -p "$INSTALL_DIR"

echo "Downloading Lightpanda ($LIGHTPANDA_VERSION) from GitHub..."
curl -L -o "$BINARY_PATH" "$DOWNLOAD_URL"
chmod a+x "$BINARY_PATH"

echo "Lightpanda installed at: $BINARY_PATH"

# Add to PATH if not already there
if ! echo "$PATH" | grep -q "$INSTALL_DIR"; then
    echo ""
    echo "Adding $INSTALL_DIR to PATH in ~/.bashrc ..."
    echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.bashrc
    export PATH="$HOME/.local/bin:$PATH"
fi

# ── 3. Verify installation ─────────────────────────────────────────────────

echo ""
echo "Verifying installation..."
if "$BINARY_PATH" --version 2>/dev/null || "$BINARY_PATH" fetch --help >/dev/null 2>&1; then
    echo "Lightpanda is working."
else
    echo "WARNING: Could not verify Lightpanda. Try running: $BINARY_PATH --help"
fi

# ── 4. Install Python CDP client (pyppeteer) ───────────────────────────────

echo ""
echo "Installing Python CDP client (pyppeteer)..."
pip install pyppeteer --quiet

echo "pyppeteer installed."

# ── 5. Create start script ─────────────────────────────────────────────────

START_SCRIPT="$(dirname "$0")/start_lightpanda.sh"

cat > "$START_SCRIPT" << 'STARTSCRIPT'
#!/bin/bash
# Start Lightpanda CDP server on localhost:9222
# ClawWork's reddit_pain_points tool connects to this automatically

BINARY="$HOME/.local/bin/lightpanda"
PORT="${LIGHTPANDA_PORT:-9222}"
HOST="${LIGHTPANDA_HOST:-127.0.0.1}"
LOG_FILE="logs/lightpanda.log"

mkdir -p logs

echo "Starting Lightpanda browser server on $HOST:$PORT ..."
echo "Logs: $LOG_FILE"
echo ""
echo "To stop: kill \$(cat logs/lightpanda.pid)"
echo ""

# Disable telemetry
export LIGHTPANDA_DISABLE_TELEMETRY=true

nohup "$BINARY" serve \
    --host "$HOST" \
    --port "$PORT" \
    --obey-robots \
    --log-format pretty \
    --log-level warn \
    > "$LOG_FILE" 2>&1 &

echo $! > logs/lightpanda.pid
echo "Lightpanda started (PID: $(cat logs/lightpanda.pid))"

# Wait and verify
sleep 2
if curl -s "http://$HOST:$PORT/json" > /dev/null 2>&1; then
    echo "Server is up: http://$HOST:$PORT"
    echo "ClawWork will detect it automatically."
else
    echo "WARNING: Server may not be ready yet. Check logs/lightpanda.log"
fi
STARTSCRIPT

chmod +x "$START_SCRIPT"

# ── 6. Summary ─────────────────────────────────────────────────────────────

echo ""
echo "=================================================="
echo " Setup Complete!"
echo "=================================================="
echo ""
echo "  Binary:  $BINARY_PATH"
echo "  CDP port: 9222 (ws://127.0.0.1:9222)"
echo ""
echo "  START the browser server:"
echo "    ./scripts/start_lightpanda.sh"
echo ""
echo "  Then run ClawWork pain point finder:"
echo "    ./run_test_agent.sh livebench/configs/pain_point_finder.json"
echo ""
echo "  Or use /clawwork command interactively:"
echo "    python -m clawmode_integration.cli agent"
echo "    > /clawwork Find pain points for freelance designers"
echo ""
echo "  NOTE: If Lightpanda is not running, the tool falls back"
echo "        to Reddit's public JSON API automatically."
echo "=================================================="
