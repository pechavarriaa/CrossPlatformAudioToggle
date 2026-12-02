# Audio Toggle for Windows

Windows 10/11, Windows PowerShell 5.1 or PowerShell 7. No third-party audio tools,
PowerShell modules, administrator session, or Teams plugins are required.

## Install and configure

From a complete checkout:

```powershell
.\install.ps1 -AddToStartup
```

Or install the published version:

```powershell
irm https://raw.githubusercontent.com/pechavarriaa/CrossPlatformAudioToggle/main/install.ps1 | iex
```

The installer stages and compiles the new files, stops only verified instances
from this installation, and preserves existing settings. Restarting after upgrade
is necessary; the interactive installer offers to launch the new tray.
Rerunning the installed `install.ps1` fetches the published version; only a
separate source checkout is used for a local-source install.

Use **Configure Devices...**, or:

```powershell
& "$env:LOCALAPPDATA\AudioToggle\toggleAudio.ps1" -Configure
```

Select outputs by number and microphones by letter or number. Blank or `-` leaves
a microphone unchanged, so output-only machines and headphones with a separate
desktop microphone are supported. `q` cancels without saving.

New selections store persistent Windows endpoint IDs and display names. Legacy
name-based profiles remain readable, but ambiguous names require reconfiguration
instead of silently choosing a device. ID-based profiles survive renames and do
not fall back to another device with the same name.

Each toggle reloads `%LOCALAPPDATA%\AudioToggle\config.json`, considers output and
microphone state for shared-output profiles, validates the target endpoints, and
sets/verifies Console, Multimedia, and Communications defaults. If any role fails,
it attempts to restore every changed role and reports any rollback failures.
Identical profiles are rejected. An unchanged microphone is never rerouted.
Legacy names normalize the old numeric prefixes inside parentheses on both saved
and enumerated names; ambiguous normalized matches still require reconfiguration.

Tray workers, one-shot toggles and app synchronization share one per-user routing
mutex, independent of installation/configuration path. It covers fresh settings,
target selection, snapshots, switching, verification, rollback and app sync.
A contending operation waits up to five seconds, then reports busy without
changing anything. The internal Teams child runs under its parent's lock.

Operations run in bounded worker processes, not the tray's UI thread. Exit waits
for an active operation; outcomes are retained in `audio_toggle.log` alongside the
configuration even when exit suppresses the final balloon. Balloons can still be
suppressed by Windows notification settings; the menu shows the latest result.

## Optional Teams device management (experimental)

Windows default-device changes do **not** necessarily override a speaker or
microphone selected inside Teams. This app therefore does not present switching
Windows Communications defaults as management of Teams' private selections.

Choose **Manage App Audio...**, or:

```powershell
& "$env:LOCALAPPDATA\AudioToggle\toggleAudio.ps1" -ConfigureApps
```

Type `yes` to opt in. Management is **off by default**. Type `n` to disable future
automation. Other apps remain unmanaged until a dedicated adapter is implemented.

With management enabled, successful system-profile switches also synchronize the
speaker and, when configured, microphone in an already-running desktop Teams.
**Sync Managed Apps Now** copies current Windows defaults without toggling them.

The adapter follows the [documented Teams Settings > Devices controls](https://support.microsoft.com/en-us/teams/notifications-settings/manage-your-device-settings-in-microsoft-teams)
using Windows UI Automation. This is **not a supported Microsoft external audio
routing API**. It never launches Teams, modifies private preference files, sends
global keystrokes, guesses screen coordinates, restarts a meeting, or requests
elevation. Settings may open or take focus. An unsupported layout, minimized or
inaccessible window, ambiguous device name, language mismatch, or privilege
boundary produces an actionable warning rather than a guessed selection.

The helper is isolated with a 20-second deadline. Supported controls must expose
unique labels and readable, selectable values. The controller reads the previous
selections before changing anything, verifies the requested values afterward,
and attempts to restore app settings on failure. A hung helper can be terminated
before rollback, so a timeout means Teams settings may require manual attention.
An app failure **keeps the successfully switched Windows defaults** and reports
partial success. Settings verification is not verification of meeting audio.

**Live Teams versions, localization, and physical audio devices need manual
testing.** Automated coverage compiles the native interop, exercises simulated
routing and accessibility controllers, and checks that disabled automation does
not interact with Teams. It does not certify every Teams release or Windows CPU.

### Device aliases and localized labels

If Teams names differ from Windows names, add exact display-name aliases keyed by
the endpoint IDs shown in the device wizard. Labels must match the installed
Teams accessibility names. The wizards preserve these customizations:

```json
{
  "managed_apps": {
    "teams": {
      "enabled": true,
      "device_names": {
        "your-output-endpoint-id": "Exact Teams speaker option",
        "your-input-endpoint-id": "Exact Teams microphone option"
      },
      "labels": {
        "menu": "Settings and more",
        "settings": "Settings",
        "devices": "Devices",
        "speaker": "Speaker",
        "microphone": "Microphone"
      }
    }
  }
}
```

Only the shown fields need to be added to your existing configuration; do not
replace your profile settings with this example. Do not select one device if
Teams exposes multiple identical option names; rename/disambiguate them first.

## Command line and troubleshooting

```powershell
& "$env:LOCALAPPDATA\AudioToggle\toggleAudio.ps1" -ToggleOnce -Json
& "$env:LOCALAPPDATA\AudioToggle\toggleAudio.ps1" -SyncApps -Json
Get-Content "$env:LOCALAPPDATA\AudioToggle\audio_toggle.log" -Tail 30
& "$env:LOCALAPPDATA\AudioToggle\uninstall.ps1"
```

CLI calls return nonzero on routing failure. A system switch with a managed-app
warning is partial success, not a system routing failure. A running tray remembers
the last profile to alternate otherwise indistinguishable shared-output states;
independent one-shot invocations can pass `-LastProfile 0` or `1` when necessary.

Native default-setting still uses the existing PolicyConfig COM mechanism rather
than a newly supported public Windows setter. HRESULTs and role readbacks are
checked; denied or unsupported operations are errors, never assumed successes.
Bluetooth reconnections can replace endpoint IDs; reconnect/reconfigure if the
saved endpoint genuinely no longer exists.

Uninstallation stops only matching `-File` invocations from the installed path,
rechecks PID identity, and waits for exit before deleting files. Other PowerShell
scripts are not terminated. If verification fails, quit Audio Toggle and retry.
Host arguments are parsed up to the actual script entry point: a `-File` token
inside command text or another script's arguments is never treated as that entry.

## Development

```powershell
powershell.exe -NoProfile -File .\tests\windows\Test-AudioToggle.ps1
pwsh -NoProfile -File .\tests\windows\Test-AudioToggle.ps1
```

The dependency-free regression harness uses simulated endpoints and app controls.
It never changes this machine's audio devices, launches Teams, or stops real app
processes. Windows CI runs both PowerShell editions.
