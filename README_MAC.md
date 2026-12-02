# Audio Toggle for macOS

A menu bar application for switching between two output/microphone profiles.
Microphones are optional, so speaker-only Mac mini/Studio setups work too.

## Install

Run in a native Terminal session:

```bash
curl -fsSL https://raw.githubusercontent.com/pechavarriaa/CrossPlatformAudioToggle/main/install_mac.sh | bash
```

Or install from a complete checkout, including unreleased changes:

```bash
git clone https://github.com/pechavarriaa/CrossPlatformAudioToggle.git
cd CrossPlatformAudioToggle
bash install_mac.sh
```

The installer installs Homebrew if necessary, Homebrew Python 3.13, and
`switchaudio-osx`. It creates an isolated Python environment under
`~/.local/share/audio_toggle/.venv`, installs the pinned dependencies from
`requirements-mac.txt`, offers device configuration, and starts a per-user
LaunchAgent. It does not modify system Python or use `--break-system-packages`.

Installation, login startup, and menu-driven configuration all use the same
virtual-environment interpreter. Reinstallation stops the installed app before
replacing its files and recreates the app-owned environment, repairing stale
Homebrew interpreter links. Device profiles and managed-app preferences are
retained unless you save a replacement configuration.

## Requirements and Apple Silicon

- The automatic installer follows [Homebrew's supported macOS requirements](https://docs.brew.sh/Installation#macos-requirements)
  (currently macOS 15 or newer). Python is installed explicitly, not assumed to be
  included with macOS.
- Apple Silicon uses native `arm64` Python and Homebrew. If Terminal is running
  under Rosetta, disable **Open using Rosetta** for Terminal and rerun installation.
- The source requires Python 3.11 or newer. The installer uses Python 3.13 for a
  consistent dependency environment; older Python 3.7-3.10 installations should
  rerun the installer.
- M1, M2, M3, M4, M5, and M6 do not need separate code paths. Compatibility depends
  on the architecture, macOS release, audio driver, and connected devices.
  Listing a chip here is not a claim of hardware certification.
- CI is configured for native arm64 macOS 15 and 26 runners. This does not replace
  physical device testing on every chip generation.

## Usage and profiles

Click the menu bar icon, then **Toggle Audio**. The latest result is also visible
in the menu, even if macOS notifications are unavailable.

Choose **Configure Devices...** to open an interactive Terminal window, or run:

```bash
"$HOME/.local/share/audio_toggle/.venv/bin/python" \
  "$HOME/.local/share/audio_toggle/audio_toggle_mac.py" --configure
```

Configuration lists device names and UIDs:

- Select each output by number.
- Select each microphone by letter or number. Enter a blank line or `-` to
  **leave the microphone unchanged**.
- Choose whether system alert sounds should follow the selected output. Existing
  configurations keep the previous behavior of switching alert sounds.
- Press Enter at the save prompt to save, or enter `n` to cancel.

Profile 1 is labeled Desktop and Profile 2 Headset, but either can use any device.
Profiles may share an output if they use different microphone settings. Identical
profiles cannot meaningfully toggle and produce a configuration error.

For AirPods or other Bluetooth headphones, try a headset-output profile with a
Mac/USB microphone. Using a Bluetooth headset's microphone can reduce playback
quality while the microphone is active; see [Apple's explanation](https://support.apple.com/en-us/102217).
Choosing a different default microphone does not override an application's
explicitly selected microphone.

## Device identity and failure recovery

Preferences are stored in `~/.config/audio_toggle/config.json`. New configurations
save exact device UIDs instead of relying on display names or transient numeric
IDs. Existing name-based preferences remain readable; reconfigure to migrate to
UIDs, especially if multiple devices have the same name.

Every toggle refreshes device availability, including after sleep/wake, Bluetooth
reconnection, or a dock change. The app does not automatically connect Bluetooth
devices, restore profiles on wake, or poll devices continuously.

The app validates the target devices before changing routes, verifies the result,
and attempts to restore the previous routes if switching fails. If a device
disconnects during recovery, the error explicitly says that routing could not be
fully restored. Reconnect the device and retry or choose a route in macOS Sound
settings.

`switch_system_audio` controls macOS system/alert sounds, not an application's
custom communication-device setting. Unmanaged apps must use **System Default**
for input/output changes to follow macOS defaults. Opt-in app management is
described below.

## Manage app-specific audio (experimental)

Choose **Manage App Audio...**, or run:

```bash
"$HOME/.local/share/audio_toggle/.venv/bin/python" \
  "$HOME/.local/share/audio_toggle/audio_toggle_mac.py" --configure-apps
```

Enable **Microsoft Teams** explicitly; the default is off. After a successful
system profile switch, Audio Toggle attempts to select that profile's speaker
and microphone in Teams' own **Settings > Devices** controls, including when
Teams has a custom setup rather than following the system default. A profile
with an unchanged microphone does not intentionally select a different Teams
microphone.

**Sync Managed Apps Now** aligns enabled apps with the current macOS output and
microphone without toggling or changing system routes. Use it after starting
Teams or granting permission. Unlike an output-only profile toggle, this explicit
action synchronizes the current default microphone too, if one is available.

Important limitations:

- Teams management uses macOS Accessibility UI automation, **not a supported
  Microsoft routing API**. It is experimental and needs validation against your
  installed Teams version before relying on it in meetings. Microsoft documents
  the [device settings UI](https://support.microsoft.com/en-us/teams/notifications-settings/manage-your-device-settings-in-microsoft-teams),
  not this adapter.
- Grant the Audio Toggle Python executable (or the launcher macOS identifies)
  access in **System Settings > Privacy & Security > Accessibility** when
  prompted. Rerun the installer to add the native Accessibility dependencies.
  Normal system-only toggling does not request this permission.
- Only an already-running Teams client is touched; the adapter never launches
  or restarts Teams. An app started later is synchronized on the next toggle or
  manual sync, not by a background watcher.
- It may briefly bring Teams Settings to the front. It restores the previous
  foreground app only if you have not switched to another app in the meantime.
  It does not close your windows, change mute state, or edit private app files.
- The adapter requires uniquely identifiable Settings/Devices controls and exact,
  unique device labels. Unknown layouts, missing devices, denied permissions,
  duplicate names, or unverified selections produce warnings rather than a false
  success. If automatic navigation is unavailable, open **Settings > Devices**
  in Teams before retrying.
- Verification concerns the selected **settings**, not actual audio transmission
  or an application's meeting-specific overrides. Check your meeting's device
  settings when necessary.
- App synchronization runs after system routing succeeds. If it fails, the new
  **system route remains selected**, and the menu/notification says the app needs
  attention. The adapter attempts to restore its prior app selections after
  partial failure; on timeout or failed recovery, inspect Teams manually.
- Only Teams currently has an adapter. Zoom, Discord, browser tabs, and other apps
  remain unmanaged; enabling an unknown adapter is rejected. Each additional app
  needs its own verified adapter rather than assuming a universal routing API.

If Teams uses different device names or localized control labels, merge optional
overrides into your existing `config.json` (do not replace your device profiles):

```json
{
  "managed_apps": {
    "teams": {
      "enabled": true,
      "device_names": {
        "your-saved-output-uid": "Exact speaker label shown in Teams"
      },
      "labels": {
        "settings": "Settings",
        "devices": "Devices",
        "speaker": "Speaker",
        "microphone": "Microphone"
      }
    }
  }
}
```

`device_names` maps saved CoreAudio UIDs to exact app labels; the default is the
CoreAudio device name. `labels` defaults to the English strings above. Overrides
are plain data, never shell commands or executable scripts. Reconfiguring devices
preserves app preferences and vice versa. Disable Teams in **Manage App Audio...**
to stop future automation; disabling does not revert selections already made.

## Startup and diagnostics

The installer creates:

```text
~/Library/LaunchAgents/com.pechavarriaa.audiotoggle.plist
```

To restart the login service:

```bash
launchctl bootout "gui/$(id -u)/com.pechavarriaa.audiotoggle"
launchctl bootstrap "gui/$(id -u)" \
  "$HOME/Library/LaunchAgents/com.pechavarriaa.audiotoggle.plist"
```

An error from `bootout` is expected if the service was not loaded. **Quit** waits
for an in-progress operation to finish, then exits the current session without
automatically relaunching the app.

Check the executable and device discovery:

```bash
"$HOME/.local/share/audio_toggle/.venv/bin/python" \
  "$HOME/.local/share/audio_toggle/audio_toggle_mac.py" --check
```

Logs are in `~/Library/Logs/audio_toggle.log` and
`~/Library/Logs/audio_toggle_error.log`. The discovered SwitchAudioSource path is
stored separately in `~/.config/audio_toggle/runtime.json`, so login startup does
not depend on Terminal's PATH.

### Notifications or configuration do not open

The menu's **Notifications** item shows permission status and help. Enable the
Python/AudioToggle entry in **System Settings > Notifications**, and check Focus
mode. Some Python distributions need an application bundle for notification
delivery; the app retains menu/log feedback rather than failing to start.

The installer includes Cocoa, UserNotifications, and Accessibility-related
wrappers at the same PyObjC version. Rerun it to repair missing dependencies.

Menu-driven configuration may request permission to control Terminal under
**System Settings > Privacy & Security > Automation**. If denied, use the explicit
configuration command above. The app does not need Accessibility or microphone
recording permission merely to change default device selections; opt-in Teams
management separately requires Accessibility.

### Single-instance protection

Only one macOS copy runs at a time. The kernel releases its file lock on exit or
crash. The `.audio_toggle.lock` file intentionally remains on disk; do not delete
it while a copy is running. See [single-instance details](SINGLE_INSTANCE_PROTECTION.md).

## Uninstall

```bash
curl -fsSL https://raw.githubusercontent.com/pechavarriaa/CrossPlatformAudioToggle/main/uninstall_mac.sh | bash
```

Or run `bash uninstall_mac.sh` from the checkout. The uninstaller removes the app,
virtual environment, and LaunchAgent, and asks whether to remove preferences.
It waits for a verified installed copy to exit, including copies started with a
relative script path. If shutdown cannot be verified, it leaves application files
and preferences intact. Lockfiles remain on disk even when preferences are removed.

## Development

Routing, mocked UI-boundary, and installer-plist tests use Python's standard
library and do not require macOS or audio hardware:

```bash
python -m unittest discover -s tests -t . -v
for script in install_mac.sh uninstall_mac.sh stop_all_instances.sh; do
  bash -n "$script"
done
```

The macOS CI jobs additionally install and import the actual native dependencies.
Before a release, check login startup, notification permission, shared-output
profiles, AirPods, USB interfaces, HDMI/Thunderbolt docks, unplug-during-switch
recovery, and sleep/wake on physical Macs. Signed/notarized `.app` distribution is
not included in this script-based installer.

Managed-app coverage includes opt-in/out, UI selection/readback, ambiguous
controls, recovery, deadlines, and foreground-app preservation using simulated
Accessibility trees. Native CI also checks the no-running-Teams helper path.
Live Teams device selection still requires a physical Mac/Teams acceptance check.

## License

MIT License. See [LICENSE](LICENSE).
