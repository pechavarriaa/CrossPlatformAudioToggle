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

# Also used by the installer before replacing application files or its environment.
stop_installed_audio_toggle() {
    local pid command executable remaining option argument script cwd install_root attempt
    launchctl bootout "gui/$(id -u)/com.pechavarriaa.audiotoggle" 2>/dev/null || true
    if launchctl print "gui/$(id -u)/com.pechavarriaa.audiotoggle" >/dev/null 2>&1; then
        echo "Error: Could not unload Audio Toggle. No application files were removed." >&2
        return 1
    fi

    if [[ ! -s "$CONFIG_DIR/.audio_toggle.lock" ]]; then
        return 0
    fi
    pid="$(cat "$CONFIG_DIR/.audio_toggle.lock")"
    if [[ ! "$pid" =~ ^[0-9]+$ ]] || [[ "$pid" -le 1 ]]; then
        echo "Error: Cannot verify the recorded Audio Toggle PID. Quit the app before continuing." >&2
        return 1
    fi
    command="$(ps -p "$pid" -o args= 2>/dev/null || true)"
    if [[ -z "$command" ]]; then
        return 0
    fi
    executable="$(ps -p "$pid" -o comm= 2>/dev/null || true)"
    executable="${executable#"${executable%%[![:space:]]*}"}"
    if [[ ! "${executable##*/}" =~ ^[Pp]ython[0-9.]*$ ]]; then
        echo "Error: PID $pid is not a verified Python process. No application files were removed." >&2
        return 1
    fi
    remaining=""
    if [[ "$command" =~ (^|/|[[:space:]])[Pp]ython[0-9.]*[[:space:]]+(.*)$ ]]; then
        remaining="${BASH_REMATCH[2]}"
        while [[ "$remaining" == -* ]]; do
            option="${remaining%%[[:space:]]*}"
            remaining="${remaining#"$option"}"
            remaining="${remaining#"${remaining%%[![:space:]]*}"}"
            case "$option" in
                --) break ;;
                -W|-X|--check-hash-based-pycs)
                    argument="${remaining%%[[:space:]]*}"
                    remaining="${remaining#"$argument"}"
                    remaining="${remaining#"${remaining%%[![:space:]]*}"}"
                    ;;
                -W?*|-X?*|--check-hash-based-pycs=*) ;;
                *)
                    if [[ ! "$option" =~ ^-[bBdEiIOPqRsSuvx]+$ ]]; then
                        remaining=""
                        break
                    fi
                    ;;
            esac
        done
    fi
    script=""
    if [[ "$remaining" =~ ^(.*/)?audio_toggle_mac[.]py([[:space:]]|$) ]]; then
        script="${BASH_REMATCH[1]}audio_toggle_mac.py"
        if [[ "$script" != /* ]]; then
            cwd="$(lsof -a -p "$pid" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p' || true)"
            if [[ -n "$cwd" ]]; then
                script="$cwd/$script"
            else
                script=""
            fi
        fi
    fi
    install_root="$(cd -- "$INSTALL_DIR" 2>/dev/null && pwd -P)" || return 1
    if [[ -z "$script" ]] || [[ "$(cd -- "${script%/*}" 2>/dev/null && pwd -P)" != "$install_root" ]]; then
        echo "Error: PID $pid cannot be verified as this installation. Quit any running copy before continuing." >&2
        return 1
    fi

    if [[ "$(ps -p "$pid" -o args= 2>/dev/null || true)" != "$command" ]]; then
        return 0
    fi
    if ! kill "$pid" 2>/dev/null; then
        if [[ -n "$(ps -p "$pid" -o args= 2>/dev/null || true)" ]]; then
            echo "Error: Could not stop Audio Toggle (PID $pid). No application files were removed." >&2
            return 1
        fi
    fi
    for attempt in {1..50}; do
        if [[ "$(ps -p "$pid" -o args= 2>/dev/null || true)" != "$command" ]]; then
            return 0
        fi
        sleep 0.1
    done
    echo "Error: Audio Toggle is still running (PID $pid). No application files were removed." >&2
    return 1
}

uninstall_audio_toggle() {
    echo -e "${CYAN}=== Audio Toggle for macOS - Uninstaller ===${NC}\n"
    if [[ "$OSTYPE" != "darwin"* ]]; then
        echo "Error: This uninstaller is for macOS only." >&2
        return 1
    fi
    stop_installed_audio_toggle || return 1
    if [ -f "$LAUNCH_AGENTS_DIR/$PLIST_NAME" ]; then
        rm -f "$LAUNCH_AGENTS_DIR/$PLIST_NAME" || return 1
        echo -e "  ${GREEN}✓${NC} Removed LaunchAgent"
    fi

    if [ -d "$INSTALL_DIR" ]; then
        rm -rf "$INSTALL_DIR" || return 1
        echo -e "  ${GREEN}✓${NC} Removed installation directory"
    fi
    if [ -d "$CONFIG_DIR" ]; then
        echo -e "\n${CYAN}Configuration directory found: $CONFIG_DIR${NC}"
        REPLY="n"
        read -p "Remove configuration? (y/N): " -n 1 -r < /dev/tty 2>/dev/null || REPLY="n"
        echo
        if [[ $REPLY =~ ^[Yy]$ ]]; then
            rm -f "$CONFIG_DIR/config.json" "$CONFIG_DIR/runtime.json" || return 1
            echo -e "  ${GREEN}✓${NC} Removed preferences (lockfiles retained for safety)"
        else
            echo -e "  Configuration kept (you can remove it manually later)"
        fi
    fi
    echo -e "\n${GREEN}=== Uninstallation Complete ===${NC}"
    echo -e "\nAudio Toggle has been removed from your system."
    echo -e "\nTo reinstall: ${CYAN}bash install_mac.sh${NC}\n"
}

if [[ "${BASH_SOURCE[0]:-$0}" == "$0" ]]; then
    uninstall_audio_toggle
fi
