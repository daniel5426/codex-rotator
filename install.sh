#!/bin/bash
# Install codex-rotator as a global command

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
LINK_PATH="/usr/local/bin/codex-rotator"
PLIST_NAME="com.codex-rotator.daemon.plist"
PLIST_DEST="$HOME/Library/LaunchAgents/$PLIST_NAME"

echo "Installing codex-rotator..."

# Create symlink
if [ -L "$LINK_PATH" ] || [ -f "$LINK_PATH" ]; then
    echo "Removing existing $LINK_PATH"
    rm "$LINK_PATH"
fi

ln -s "$SCRIPT_DIR/codex_rotator.py" "$LINK_PATH"
echo "Installed: $LINK_PATH -> $SCRIPT_DIR/codex_rotator.py"

# Create data directories
mkdir -p ~/.codex-rotator/accounts
echo "Created: ~/.codex-rotator/"

# Generate the LaunchAgent plist with correct paths for this user
mkdir -p "$HOME/Library/LaunchAgents"
cat > "$PLIST_DEST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.codex-rotator.daemon</string>
    <key>ProgramArguments</key>
    <array>
        <string>/usr/bin/python3</string>
        <string>$SCRIPT_DIR/codex_rotator.py</string>
        <string>daemon</string>
    </array>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>StandardOutPath</key>
    <string>$HOME/.codex-rotator/daemon-stdout.log</string>
    <key>StandardErrorPath</key>
    <string>$HOME/.codex-rotator/daemon-stderr.log</string>
</dict>
</plist>
EOF

echo "Created LaunchAgent: $PLIST_DEST"

echo ""
echo "Done! You can now use 'codex-rotator' from anywhere."
echo ""
echo "Quick start:"
echo "  1. Log into your first Codex account in the app"
echo "  2. Run: codex-rotator save account1"
echo "  3. Log into your second account in the app"
echo "  4. Run: codex-rotator save account2"
echo "  5. Run: codex-rotator daemon              (run manually in terminal)"
echo ""
echo "  Or to auto-start on login:"
echo "  launchctl load $PLIST_DEST"
