#!/bin/bash
set -euo pipefail

INSTALL_DIR="$HOME/.local/share/audio_toggle"
CONFIG_DIR="$HOME/.config/audio_toggle"
PYTHON="${AUDIO_TOGGLE_PYTHON:-/usr/bin/python3}"
[[ ! -L "$INSTALL_DIR" ]] || { echo "Refusing to remove files through a symlinked installation directory." >&2; exit 1; }
HELPER="$INSTALL_DIR/audio_toggle_linux_lifecycle.py"
TEMP_HELPER=""
trap 'if [[ -n "$TEMP_HELPER" ]]; then rm -f -- "$TEMP_HELPER"; fi' EXIT
if [[ ! -f "$HELPER" ]]; then
    source_dir=""
    if [[ -n "${BASH_SOURCE[0]:-}" && -f "${BASH_SOURCE[0]}" ]]; then
        source_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
    fi
    if [[ -n "$source_dir" && -f "$source_dir/audio_toggle_linux_lifecycle.py" ]]; then
        HELPER="$source_dir/audio_toggle_linux_lifecycle.py"
    else
        TEMP_HELPER="$(mktemp "${TMPDIR:-/tmp}/audio-toggle-stop.XXXXXXXX")"
        curl --fail --silent --show-error --location --max-time 30 \
            "https://raw.githubusercontent.com/pechavarriaa/CrossPlatformAudioToggle/main/audio_toggle_linux_lifecycle.py" -o "$TEMP_HELPER"
        HELPER="$TEMP_HELPER"
    fi
fi
"$PYTHON" "$HELPER" --stop "$INSTALL_DIR/audio_toggle_linux.py"
rm -f -- "$HOME/.local/share/applications/audio-toggle.desktop" "$HOME/.config/autostart/audio-toggle.desktop"
for file in audio_toggle_core.py audio_toggle_linux_core.py audio_toggle_linux.py audio_toggle_linux_lifecycle.py uninstall_linux.sh; do
    rm -f -- "$INSTALL_DIR/$file"
done
if [[ -d "$INSTALL_DIR/__pycache__" && ! -L "$INSTALL_DIR" ]]; then
    rm -rf -- "$INSTALL_DIR/__pycache__"
fi
rmdir -- "$INSTALL_DIR" 2>/dev/null || true
reply=n
if read -r -p "Remove saved profiles and the Linux app log? [y/N]: " reply 2>/dev/null </dev/tty; then
    if [[ "$reply" =~ ^[Yy]([Ee][Ss])?$ ]]; then
        rm -f -- "$CONFIG_DIR/config.json" "$CONFIG_DIR/audio_toggle.log"
    fi
fi
echo "Audio Toggle uninstalled. Lock files are retained to preserve safe locking inodes."
