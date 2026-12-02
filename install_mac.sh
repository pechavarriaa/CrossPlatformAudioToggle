#!/bin/bash
# Install the macOS menu bar app into an isolated, user-owned environment.

set -euo pipefail

INSTALL_DIR="$HOME/.local/share/audio_toggle"
CONFIG_DIR="$HOME/.config/audio_toggle"
SCRIPT_NAME="audio_toggle_mac.py"
LABEL="com.pechavarriaa.audiotoggle"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"
PYTHON_FORMULA="python@3.13"
SOURCE_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]:-install_mac.sh}")" && pwd)"
DOWNLOAD_BASE="https://raw.githubusercontent.com/pechavarriaa/CrossPlatformAudioToggle/main"

echo "=== Audio Toggle for macOS - Installer ==="

if [[ "$OSTYPE" != "darwin"* ]]; then
    echo "Error: This installer is for macOS only." >&2
    exit 1
fi

APPLE_SILICON="$(sysctl -n hw.optional.arm64 2>/dev/null || echo 0)"
if [[ "$APPLE_SILICON" == "1" ]]; then
    if [[ "$(uname -m)" != "arm64" ]]; then
        echo "Error: Run this installer in a native Apple Silicon Terminal, not under Rosetta." >&2
        echo "Disable 'Open using Rosetta' for Terminal and rerun the installer." >&2
        exit 1
    fi
    BREW="/opt/homebrew/bin/brew"
else
    BREW="$(command -v brew || true)"
    BREW="${BREW:-/usr/local/bin/brew}"
fi
if [[ ! -x "$BREW" ]]; then
    echo "Installing Homebrew..."
    /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
fi
if [[ ! -x "$BREW" ]]; then
    echo "Error: Homebrew is not available at $BREW." >&2
    exit 1
fi
eval "$("$BREW" shellenv)"

for formula in "$PYTHON_FORMULA" switchaudio-osx; do
    if ! "$BREW" list --versions "$formula" >/dev/null 2>&1; then
        "$BREW" install "$formula"
    fi
done
PYTHON="$("$BREW" --prefix "$PYTHON_FORMULA")/bin/python3.13"
SWITCH_AUDIO_SOURCE="$("$BREW" --prefix switchaudio-osx)/bin/SwitchAudioSource"
if [[ ! -x "$PYTHON" || ! -x "$SWITCH_AUDIO_SOURCE" ]]; then
    echo "Error: Homebrew Python or SwitchAudioSource is missing. Run brew doctor." >&2
    exit 1
fi
if [[ "$APPLE_SILICON" == "1" ]]; then
    "$PYTHON" -c 'import platform, sys; sys.exit(0 if platform.machine() == "arm64" else "Native arm64 Python is required.")'
fi

mkdir -p "$INSTALL_DIR/icons" "$CONFIG_DIR" "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"
if [[ -f "$SOURCE_DIR/$SCRIPT_NAME" ]]; then
    if [[ "$SOURCE_DIR" != "$INSTALL_DIR" ]]; then
        cp "$SOURCE_DIR/uninstall_mac.sh" "$INSTALL_DIR/uninstall_mac.sh"
    fi
else
    curl -fsSL "$DOWNLOAD_BASE/uninstall_mac.sh" -o "$INSTALL_DIR/uninstall_mac.sh"
fi
source "$INSTALL_DIR/uninstall_mac.sh"
stop_installed_audio_toggle

for file in "$SCRIPT_NAME" audio_toggle_core.py audio_toggle_apps.py requirements-mac.txt; do
    if [[ -f "$SOURCE_DIR/$SCRIPT_NAME" ]]; then
        if [[ ! -f "$SOURCE_DIR/$file" ]]; then
            echo "Error: $SOURCE_DIR/$file is missing. Use a complete checkout or the online installer." >&2
            exit 1
        fi
        if [[ "$SOURCE_DIR" != "$INSTALL_DIR" ]]; then
            cp "$SOURCE_DIR/$file" "$INSTALL_DIR/$file"
        fi
    else
        curl -fsSL "$DOWNLOAD_BASE/$file" -o "$INSTALL_DIR/$file"
    fi
done
if [[ -f "$SOURCE_DIR/icons/speaker_template.png" ]]; then
    if [[ "$SOURCE_DIR" != "$INSTALL_DIR" ]]; then
        cp "$SOURCE_DIR/icons/speaker_template.png" "$INSTALL_DIR/icons/speaker_template.png"
    fi
elif ! curl -fsSL "$DOWNLOAD_BASE/icons/speaker_template.png" -o "$INSTALL_DIR/icons/speaker_template.png"; then
    echo "Warning: Could not download the icon. The app will use its fallback icon."
fi

echo "Installing isolated Python dependencies..."
if [[ -L "$INSTALL_DIR/.venv" ]]; then
    echo "Error: Refusing to clear a symlinked virtual environment. Move it aside and rerun the installer." >&2
    exit 1
fi
"$PYTHON" -m venv --clear "$INSTALL_DIR/.venv"
VENV_PYTHON="$INSTALL_DIR/.venv/bin/python"
"$VENV_PYTHON" -m pip install --disable-pip-version-check -r "$INSTALL_DIR/requirements-mac.txt"
"$VENV_PYTHON" -c 'import rumps, AppKit, UserNotifications, ApplicationServices'

"$VENV_PYTHON" - "$CONFIG_DIR/runtime.json" "$SWITCH_AUDIO_SOURCE" "$PLIST" "$INSTALL_DIR" <<'PY'
import json
import os
import plistlib
import sys
from pathlib import Path

runtime, executable, plist, install_dir = sys.argv[1:]
with open(runtime, "w", encoding="utf-8") as file:
    json.dump({"switch_audio_source": executable}, file, indent=2)
home = Path.home()
agent = {
    "Label": "com.pechavarriaa.audiotoggle",
    "ProgramArguments": [sys.executable, "-u", str(Path(install_dir) / "audio_toggle_mac.py")],
    "RunAtLoad": True,
    "KeepAlive": False,
    "LimitLoadToSessionType": "Aqua",
    "StandardOutPath": str(home / "Library/Logs/audio_toggle.log"),
    "StandardErrorPath": str(home / "Library/Logs/audio_toggle_error.log"),
}
temporary = plist + ".tmp"
with open(temporary, "wb") as file:
    plistlib.dump(agent, file)
os.replace(temporary, plist)
PY

"$VENV_PYTHON" "$INSTALL_DIR/$SCRIPT_NAME" --check
plutil -lint "$PLIST"

echo
printf "Configure audio devices now? (Y/n): "
REPLY="n"
read -r REPLY < /dev/tty 2>/dev/null || REPLY="n"
if [[ ! "$REPLY" =~ ^[Nn]$ ]]; then
    "$VENV_PYTHON" "$INSTALL_DIR/$SCRIPT_NAME" --configure
fi

launchctl bootstrap "$DOMAIN" "$PLIST"
RUNNING=0
for attempt in {1..10}; do
    if launchctl print "$DOMAIN/$LABEL" 2>/dev/null | grep 'state = running' >/dev/null; then
        RUNNING=1
        break
    fi
    sleep 1
done
if [[ "$RUNNING" != "1" ]]; then
    echo "Error: Audio Toggle did not stay running. See ~/Library/Logs/audio_toggle_error.log." >&2
    exit 1
fi

echo
echo "Audio Toggle is installed and running in your menu bar."
echo "Installation: $INSTALL_DIR"
echo "Configuration: $CONFIG_DIR"
echo "To reconfigure, use the menu or run:"
printf '  %q %q --configure\n' "$VENV_PYTHON" "$INSTALL_DIR/$SCRIPT_NAME"
echo "To uninstall: bash uninstall_mac.sh"
