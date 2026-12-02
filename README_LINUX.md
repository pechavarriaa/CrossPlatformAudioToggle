# Audio Toggle for Linux

Two audio profiles for PulseAudio and PipeWire's PulseAudio compatibility service
(`pipewire-pulse`). Requires Python 3.10+ and `pactl`. The tray additionally needs
GTK3, PyGObject, and AyatanaAppIndicator3 (with an AppIndicator3 fallback).
GNOME needs an AppIndicator extension; other supported desktops include KDE,
XFCE, Cinnamon, MATE, and Budgie.

## Install

From a complete checkout:

```bash
bash install_linux.sh
```

Or install the published version:

```bash
curl -fsSL https://raw.githubusercontent.com/pechavarriaa/CrossPlatformAudioToggle/main/install_linux.sh | bash
```

The installer checks dependencies before installing missing packages, stages a
complete revision, validates Python/shell syntax, stops verified existing
instances, and preserves preferences. It does not replace your audio server.
It supports apt, dnf, pacman and zypper; unsupported distributions can install
the dependencies manually. Older distributions must supply Python 3.10+.
Use `AUDIO_TOGGLE_PYTHON=/path/to/system/python3` if necessary; a virtualenv
without distribution GI bindings is not suitable for the tray.

Launch **Audio Toggle** from your application menu. An XDG autostart entry also
starts it at the next desktop login. Generated desktop entries handle spaces,
quotes, shell metacharacters, and `%` in installation paths.

## Configure devices

Use **Configure Devices...**, or the GTK-free wizard:

```bash
/usr/bin/python3 "$HOME/.local/share/audio_toggle/audio_toggle_linux.py" --configure
```

Select both outputs. A microphone can be left **unchanged** independently in each
profile. The CLI accepts microphone letters or numbers, including devices beyond
the letter list. Blank or `-` means unchanged, `q` cancels, and EOF never saves a
partial configuration. Monitor sources are excluded from the wizard.

New selections store symbolic PulseAudio/PipeWire names plus friendly
descriptions, never transient numeric indexes. Existing Linux string settings
are interpreted as their original symbolic names. Endpoint renames do not
silently select a different device with a matching description; reconnect or
reconfigure when the actual symbolic name changes.

Settings live in `~/.config/audio_toggle/config.json`. Wizards preserve unrelated
fields; saves merge edited fields against the latest file under a lock and
replace JSON atomically. Every operation reloads settings.
Routing transactions across all configuration paths share a per-user lock in the
system account home's `.cache/audio_toggle` directory (not the selected config
directory or an overridden `HOME`). This conservatively serializes the user's
audio operations, including operations on different audio servers.

## Verified defaults and active app audio

Each toggle validates all requested target devices before changing anything,
sets and reads back the server defaults, and attempts to restore prior defaults
on failure. Rollback failures are reported. Shared-output profiles consider the
microphone and last successful profile; identical profiles are rejected.
Output-only profiles never query or switch microphones.

**Changing a default does not reliably move already-running app streams.**
The configuration dialog therefore offers two separate options, both **off by
default**:

- **Move active playback streams** to the selected output.
- **Move active recordings/calls** to the selected microphone, only when that
  profile specifies one. This can change the microphone in a live call; enable
  it only if that is what you want.

The same options can be added to your existing JSON:

```json
{
  "move_playback_streams": true,
  "move_recording_streams": false
}
```

Keep your device/profile fields; this example only shows the additional flags.

Moves use `pactl move-sink-input`/`move-source-output` after defaults are verified.
Only client-owned streams are considered, not server-owned remap/loopback
infrastructure. Readbacks distinguish confirmed moves, streams that ended
naturally, and failures. Each direction has a five-second total budget and a
64-stream limit. A stream failure is **partial success**: verified defaults stay
switched and warnings identify remaining work. Stream moves are best effort and
are not rolled back.

This works at the audio-server layer, including browser/PWA audio such as Teams,
but **does not edit private Teams/browser preferences or guarantee meeting
audio**. Apps can reject a move, recreate a stream, or reassert their own choice.
ALSA-only apps and apps bypassing the PulseAudio compatibility server cannot be
managed this way. Select "system/default" in an app when persistent following is
desired. No Linux-specific private Teams adapter is included.

## CLI and diagnostics

These commands work without GTK, a tray, or a display:

```bash
python3 audio_toggle_linux.py --check
python3 audio_toggle_linux.py --toggle
python3 audio_toggle_linux.py --toggle --config /path/to/config.json
```

`--toggle` exits `0` on success, `1` on routing/configuration failure, and `2` when
defaults switched but stream movement had warnings. A running tray remembers
otherwise indistinguishable states. Independent one-shot calls can supply
`--last-profile 0` or `1` when needed.

`pactl` is discovered on `PATH`; commands use the C locale and a five-second
per-command timeout. JSON enumeration is preferred; older clients with no JSON
option use C-locale text enumeration. Legacy default-query commands also fall
back to `pactl info`. An unreachable server or malformed data is an error, not
an empty device list.

The tray runs device operations, configuration saves, and notifications off the
GTK thread. Quit waits for an active operation and records its outcome in
`~/.config/audio_toggle/audio_toggle.log`, even if the notification is suppressed.
Notifications require optional `notify-send` and a desktop notification service;
the menu and log remain available without them.

For server issues, start with `pactl info`. On PipeWire check that
`pipewire-pulse` is running in your user session. On GNOME check the indicator
extension. Unexpected instance-lock errors stop startup rather than allowing
multiple trays. Persistent lock files are intentional: they are never unlinked
while another process might hold their inode.

## Uninstall

```bash
bash "$HOME/.local/share/audio_toggle/uninstall_linux.sh"
```

Uninstall and upgrade inspect same-user `/proc` identities, recognize Python
interpreter options and relative script paths, use PID handles to avoid PID
reuse, and wait for the exact installation's processes to stop before modifying
files. They do not use broad `pkill -f`. Linux pidfd support is required for
automated shutdown; if it is unavailable or shutdown times out, quit Audio Toggle
manually and retry. There is no forced kill during a routing operation.
Preferences are kept unless removal is explicitly confirmed. Lock inodes and
unrecognized installation files are preserved.
The checkout's `stop_all_instances.sh` uses the same verified Linux lifecycle
helper for the standard installation and current checkout, waits for shutdown,
and never unlinks instance-lock files.

## Development

```bash
python3 -m unittest discover -s tests -t . -v
```

The standard-library suite uses simulated endpoints and does not change host
audio. Linux CI additionally starts an **owned private PulseAudio server** with
null sinks/remapped test microphones, verifies real playback/recording stream
moves, and tests GTK startup, desktop entries, upgrade, and targeted shutdown
under Xvfb. It never connects to the host audio server.

To run those native tests on a disposable Linux environment with PulseAudio
utilities, GTK/GI, AyatanaAppIndicator, Xvfb and desktop-file-utils installed:

```bash
AUDIO_TOGGLE_NATIVE_TESTS=1 AUDIO_TOGGLE_NATIVE_GTK=1 \
  xvfb-run -a /usr/bin/python3 -m unittest tests.test_linux_native -v
```

Real Bluetooth/USB devices, desktop notification services, PipeWire policies,
and individual meeting applications still need manual testing.
