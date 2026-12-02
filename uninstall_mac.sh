#!/bin/bash
#
# Audio Toggle Uninstaller for macOS
# Removes the Audio Toggle menu bar application
#

INSTALL_DIR="$HOME/.local/share/audio_toggle"
CONFIG_DIR="$HOME/.config/audio_toggle"
PLIST_NAME="com.pechavarriaa.audiotoggle.plist"
LAUNCH_AGENTS_DIR="$HOME/Library/LaunchAgents"

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
CYAN='\033[0;36m'
NC='\033[0m' # No Color

echo -e "${CYAN}=== Audio Toggle for macOS - Uninstaller ===${NC}\n"

if [[ "$OSTYPE" != "darwin"* ]]; then
    echo "Error: This uninstaller is for macOS only." >&2
    exit 1
fi

# Stop the LaunchAgent
if [ -f "$LAUNCH_AGENTS_DIR/$PLIST_NAME" ]; then
    echo -e "${CYAN}Stopping Audio Toggle...${NC}"
    launchctl bootout "gui/$(id -u)/com.pechavarriaa.audiotoggle" 2>/dev/null || true
    rm -f "$LAUNCH_AGENTS_DIR/$PLIST_NAME"
    echo -e "  ${GREEN}✓${NC} Removed LaunchAgent"
fi

# Stop a manually started copy only when its PID still belongs to this installation.
if [ -f "$CONFIG_DIR/.audio_toggle.lock" ]; then
    PID="$(cat "$CONFIG_DIR/.audio_toggle.lock")"
    if [[ "$PID" =~ ^[0-9]+$ ]] && [[ "$PID" -gt 1 ]]; then
        COMMAND="$(ps -p "$PID" -o args= 2>/dev/null || true)"
        if [[ "$COMMAND" == *"$INSTALL_DIR/audio_toggle_mac.py"* ]]; then
            kill "$PID" 2>/dev/null || true
        fi
    fi
fi

# Remove installation directory
if [ -d "$INSTALL_DIR" ]; then
    rm -rf "$INSTALL_DIR"
    echo -e "  ${GREEN}✓${NC} Removed installation directory"
fi

# Ask about config
if [ -d "$CONFIG_DIR" ]; then
    echo -e "\n${CYAN}Configuration directory found: $CONFIG_DIR${NC}"
    REPLY="n"
    read -p "Remove configuration? (y/N): " -n 1 -r < /dev/tty 2>/dev/null || REPLY="n"
    echo
    if [[ $REPLY =~ ^[Yy]$ ]]; then
        rm -rf "$CONFIG_DIR"
        echo -e "  ${GREEN}✓${NC} Removed configuration"
    else
        echo -e "  Configuration kept (you can remove it manually later)"
    fi
fi

echo -e "\n${GREEN}=== Uninstallation Complete ===${NC}"
echo -e "\nAudio Toggle has been removed from your system."
echo -e "\nTo reinstall: ${CYAN}bash install_mac.sh${NC}\n"
