#!/bin/bash
set -euo pipefail

INSTALL_DIR="$HOME/.local/share/audio_toggle"
CONFIG_DIR="$HOME/.config/audio_toggle"
PYTHON="${AUDIO_TOGGLE_PYTHON:-/usr/bin/python3}"
FILES=(audio_toggle_core.py audio_toggle_linux_core.py audio_toggle_linux.py audio_toggle_linux_lifecycle.py uninstall_linux.sh)

check_dependencies() {
    command -v pactl >/dev/null && "$PYTHON" -c '
import gi, sys
assert sys.version_info >= (3, 10)
gi.require_version("Gtk", "3.0")
try:
    gi.require_version("AyatanaAppIndicator3", "0.1")
except ValueError:
    gi.require_version("AppIndicator3", "0.1")
' >/dev/null 2>&1
}

if ! check_dependencies; then
    echo "Installing missing Linux desktop/audio dependencies..."
    if command -v apt-get >/dev/null; then
        sudo apt-get update
        sudo apt-get install -y python3 python3-gi gir1.2-gtk-3.0 gir1.2-ayatanaappindicator3-0.1 pulseaudio-utils libnotify-bin
    elif command -v dnf >/dev/null; then
        sudo dnf install -y python3 python3-gobject gtk3 libayatana-appindicator-gtk3 pulseaudio-utils libnotify
    elif command -v pacman >/dev/null; then
        sudo pacman -S --needed --noconfirm python python-gobject gtk3 libayatana-appindicator libpulse libnotify
    elif command -v zypper >/dev/null; then
        sudo zypper --non-interactive install python3 python3-gobject gtk3 typelib-1_0-AyatanaAppIndicator3-0_1 pulseaudio-utils libnotify-tools
    else
        echo "Install Python 3.10+, python3-gi, GTK3, AyatanaAppIndicator3/AppIndicator3 and pactl manually." >&2
        exit 1
    fi
fi
check_dependencies || { echo "Dependencies unavailable. Select a compatible system Python with AUDIO_TOGGLE_PYTHON." >&2; exit 1; }

SOURCE_DIR=""
if [[ -n "${BASH_SOURCE[0]:-}" && -f "${BASH_SOURCE[0]}" ]]; then
    SOURCE_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
fi
STAGE="$(mktemp -d "${TMPDIR:-/tmp}/audio-toggle.XXXXXXXX")"
trap 'rm -rf -- "$STAGE"' EXIT

if [[ -n "$SOURCE_DIR" ]]; then
    for file in "${FILES[@]}"; do
        [[ -f "$SOURCE_DIR/$file" ]] || { echo "Incomplete checkout: missing $file" >&2; exit 1; }
        cp -- "$SOURCE_DIR/$file" "$STAGE/$file"
    done
else
    command -v curl >/dev/null || { echo "curl is required for remote installation." >&2; exit 1; }
    ref="${AUDIO_TOGGLE_REF:-main}"
    encoded_ref="$("$PYTHON" -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$ref")"
    commit="$(curl --fail --silent --show-error --location --max-time 30 \
        "https://api.github.com/repos/pechavarriaa/CrossPlatformAudioToggle/commits/$encoded_ref" |
        "$PYTHON" -c 'import json, re, sys; sha=json.load(sys.stdin)["sha"]; assert re.fullmatch("[0-9a-f]{40}", sha); print(sha)')"
    for file in "${FILES[@]}"; do
        curl --fail --silent --show-error --location --max-time 30 \
            "https://raw.githubusercontent.com/pechavarriaa/CrossPlatformAudioToggle/$commit/$file" -o "$STAGE/$file"
    done
fi

"$PYTHON" -m py_compile "$STAGE/audio_toggle_core.py" "$STAGE/audio_toggle_linux_core.py" \
    "$STAGE/audio_toggle_linux.py" "$STAGE/audio_toggle_linux_lifecycle.py"
bash -n "$STAGE/uninstall_linux.sh"
"$PYTHON" "$STAGE/audio_toggle_linux_lifecycle.py" --desktop "$PYTHON" \
    "$INSTALL_DIR/audio_toggle_linux.py" > "$STAGE/audio-toggle.desktop"
if command -v desktop-file-validate >/dev/null; then
    desktop-file-validate "$STAGE/audio-toggle.desktop"
fi

[[ ! -L "$INSTALL_DIR" ]] || { echo "Refusing to overwrite a symlinked installation directory." >&2; exit 1; }
for file in "${FILES[@]}"; do
    [[ ! -L "$INSTALL_DIR/$file" ]] || { echo "Refusing to overwrite symlink: $INSTALL_DIR/$file" >&2; exit 1; }
done
"$PYTHON" "$STAGE/audio_toggle_linux_lifecycle.py" --stop "$INSTALL_DIR/audio_toggle_linux.py"
mkdir -p -- "$INSTALL_DIR" "$CONFIG_DIR" "$HOME/.local/share/applications" "$HOME/.config/autostart"
for file in "${FILES[@]}"; do
    install -m 644 -- "$STAGE/$file" "$INSTALL_DIR/$file"
done
install -m 644 -- "$STAGE/audio-toggle.desktop" "$HOME/.local/share/applications/audio-toggle.desktop"
install -m 644 -- "$STAGE/audio-toggle.desktop" "$HOME/.config/autostart/audio-toggle.desktop"
printf 'Audio Toggle installed. Existing configuration was preserved.\nConfigure: %q %q --configure\n' \
    "$PYTHON" "$INSTALL_DIR/audio_toggle_linux.py"
echo "Launch Audio Toggle from your application menu; it also starts at your next desktop login."
