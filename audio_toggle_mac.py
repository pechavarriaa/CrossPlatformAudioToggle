#!/usr/bin/env python3
"""macOS Audio Device Toggle menu bar application."""

import atexit
import fcntl
import json
import os
import shlex
import subprocess
import sys
import threading
from pathlib import Path

from audio_toggle_core import (
    CONFIG_DIR, CONFIG_FILE, AudioError, AudioRouter, AudioSource, Profile,
    read_config, update_config,
)
from audio_toggle_apps import SUPPORTED_APPS, managed_app_settings, sync_managed_apps


AUDIO_TOGGLE_ID = "AudioToggle-pechavarriaa-CrossPlatformAudioToggle-v1.0"

try:
    import rumps
    from AppKit import NSApplication, NSApplicationActivationPolicyAccessory
    from Foundation import NSBundle
    from PyObjCTools.AppHelper import callAfter
except ImportError:
    print("macOS dependencies are missing. Run install_mac.sh to repair the installation.")
    sys.exit(1)

try:
    import UserNotifications
except ImportError:
    UserNotifications = None


class AudioToggle(rumps.App):
    def __init__(self):
        icon_path = Path(__file__).resolve().parent / "icons" / "speaker_template.png"
        icon_loaded = False
        if icon_path.exists():
            try:
                from AppKit import NSImage
                image = NSImage.alloc().initByReferencingFile_(str(icon_path))
                if image and image.isValid():
                    super().__init__("AudioToggle", icon=str(icon_path), template=True, quit_button=None)
                    icon_loaded = True
            except Exception:
                pass
        if not icon_loaded:
            super().__init__("AudioToggle", title="🔊", quit_button=None)
        self.lockfile = None
        self.lockfile_path = CONFIG_DIR / ".audio_toggle.lock"
        self.lockfile_path.parent.mkdir(parents=True, exist_ok=True)
        if not self._acquire_lock():
            print("Audio Toggle is already running.")
            sys.exit(0)
        self.router = None
        self._worker_active = False
        self._quit_requested = False
        self._un_center = None
        self._notifications_allowed = False
        self._toggle_item = rumps.MenuItem("Toggle Audio", callback=self.toggle_audio)
        self._status_item = rumps.MenuItem("Ready")
        self._notification_item = rumps.MenuItem(
            "Notifications: checking...", callback=self.notification_help
        )
        self.menu = [
            self._toggle_item,
            self._status_item,
            rumps.separator,
            rumps.MenuItem("Configure Devices...", callback=self.configure_devices),
            rumps.MenuItem("Manage App Audio...", callback=self.configure_apps),
            rumps.MenuItem("Sync Managed Apps Now", callback=self.sync_apps),
            self._notification_item,
            rumps.separator,
            rumps.MenuItem("Quit", callback=self.quit_app),
        ]
        self._setup_notifications()

    def _acquire_lock(self):
        self.lockfile = self.lockfile_path.open("a+")
        try:
            fcntl.flock(self.lockfile.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.lockfile.close()
            self.lockfile = None
            return False
        self.lockfile.seek(0)
        self.lockfile.truncate()
        self.lockfile.write(str(os.getpid()))
        self.lockfile.flush()
        atexit.register(self._release_lock)
        return True

    def _release_lock(self):
        if self.lockfile is not None:
            fcntl.flock(self.lockfile.fileno(), fcntl.LOCK_UN)
            self.lockfile.close()
            self.lockfile = None
        # Keep the inode in place so waiting processes cannot lock different files.

    def _setup_notifications(self):
        try:
            if UserNotifications is None or not NSBundle.mainBundle().bundleIdentifier():
                self._notification_item.title = "Notifications: unavailable (click for help)"
                return
            self._un_center = UserNotifications.UNUserNotificationCenter.currentNotificationCenter()
            self._un_center.requestAuthorizationWithOptions_completionHandler_(
                UserNotifications.UNAuthorizationOptionAlert | UserNotifications.UNAuthorizationOptionSound,
                lambda granted, error: callAfter(self._notification_permission, granted, error),
            )
        except Exception as error:
            print(f"Notification setup failed: {error}")
            self._un_center = None
            self._notification_item.title = "Notifications: unavailable (click for help)"

    def _notification_permission(self, granted, error):
        self._notifications_allowed = bool(granted) and error is None
        status = "enabled" if self._notifications_allowed else "disabled (click for help)"
        self._notification_item.title = f"Notifications: {status}"
        if error is not None:
            print(f"Notification permission error: {error}")

    def notification_help(self, _):
        rumps.alert(
            title="Audio Toggle Notifications",
            message=(
                "Enable notifications for Python or AudioToggle in System Settings > Notifications. "
                "If unavailable, rerun install_mac.sh. Some Python distributions need an app bundle "
                "for notification delivery. The menu always shows the latest result, and details "
                "are written to ~/Library/Logs/audio_toggle.log."
            ),
        )

    def _start_operation(self, operation):
        if self._worker_active or self._quit_requested:
            return
        self._worker_active = True
        self._toggle_item.title = "Working..."

        def work():
            try:
                result = operation()
            except Exception as error:
                callAfter(self._finish_operation, None, error)
            else:
                callAfter(self._finish_operation, result, None)

        threading.Thread(target=work, daemon=True).start()

    def _finish_operation(self, result, error):
        self._worker_active = False
        self._toggle_item.title = "Toggle Audio"
        if self._quit_requested:
            if error is not None:
                print(f"Audio Toggle: {error}", flush=True)
            elif result is not None:
                print(f"{result[0]}: {result[1]}", flush=True)
            rumps.quit_application()
            return
        if error is not None:
            self.show_notification("Audio Toggle", str(error))
        elif result is not None:
            self.show_notification(*result)

    def toggle_audio(self, _):
        def toggle():
            config = read_config()
            settings = managed_app_settings(config)
            if self.router is None:
                self.router = AudioRouter(AudioSource())
            profile = self.router.toggle(config)
            return self._profile_feedback(profile, sync_managed_apps(profile, settings), switched=True)

        self._start_operation(toggle)

    def sync_apps(self, _):
        def synchronize():
            settings = managed_app_settings(read_config())
            if not settings:
                raise AudioError("No managed apps are enabled. Choose 'Manage App Audio...' first.")
            source = AudioSource()
            output = source.current("output")
            input_device = source.current("input") if source.devices("input") else None
            profile = Profile("Current system audio", output, input_device)
            return self._profile_feedback(profile, sync_managed_apps(profile, settings))

        self._start_operation(synchronize)

    def _profile_feedback(self, profile, results, switched=False):
        input_name = profile.input.name if profile.input else "Unchanged"
        lines = [profile.name, f"🔊 {profile.output.name}", f"🎤 {input_name}"]
        if any(result.status == "failed" for result in results):
            lines.insert(0, "System audio switched; app setup needs attention." if switched else "App setup needs attention.")
        lines.extend(f"{result.app}: {result.detail}" for result in results)
        return "Audio Toggle", "\n".join(lines)

    def show_notification(self, title, message):
        self._status_item.title = message.splitlines()[0][:90] if message else title
        print(f"{title}: {message}", flush=True)
        if self._un_center is not None and self._notifications_allowed:
            try:
                content = UserNotifications.UNMutableNotificationContent.alloc().init()
                content.setTitle_(title)
                content.setBody_(message)
                request = UserNotifications.UNNotificationRequest.requestWithIdentifier_content_trigger_(
                    "audio-toggle", content, None
                )
                self._un_center.addNotificationRequest_withCompletionHandler_(
                    request,
                    lambda error: print(f"Notification delivery failed: {error}", flush=True) if error else None,
                )
            except Exception as error:
                print(f"Notification error: {error}", flush=True)

    def configure_devices(self, _):
        self._open_configuration("--configure")

    def configure_apps(self, _):
        self._open_configuration("--configure-apps")

    def _open_configuration(self, mode):
        command = shlex.join([
            sys.executable, str(Path(__file__).resolve()), mode,
        ])
        # JSON string quoting is also valid for the AppleScript string used here.
        applescript = (
            'tell application "Terminal"\nactivate\n'
            f'do script {json.dumps(command, ensure_ascii=False)}\nend tell'
        )

        def configure():
            try:
                subprocess.run(
                    ["osascript", "-e", applescript], check=True, capture_output=True,
                    text=True, timeout=30,
                )
            except subprocess.CalledProcessError as error:
                raise AudioError(
                    "Could not open Terminal. Allow Terminal automation in System Settings > "
                    "Privacy & Security > Automation, or run the configuration command manually."
                ) from error
            return None

        self._start_operation(configure)

    def quit_app(self, _):
        if self._worker_active:
            self._quit_requested = True
            self._status_item.title = "Quitting after the current operation finishes..."
            return
        rumps.quit_application()


class ConfigurationCancelled(Exception):
    pass


def read_input_line(tty_file):
    line = tty_file.readline()
    if line == "":
        raise ConfigurationCancelled()
    return line.strip()


def _select_device(devices, tty_file, prompt, optional=False):
    print(prompt, end="", flush=True)
    selection = read_input_line(tty_file)
    if selection.lower() == "q":
        raise ConfigurationCancelled()
    if optional and selection in ("", "-"):
        return None
    letters = "ABCDEFGHIJKLMNOPRSTUVWXYZ"
    if optional and selection.upper() in letters and len(selection) == 1:
        index = letters.index(selection.upper())
    elif selection.isdecimal():
        index = int(selection)
    else:
        raise AudioError(f"Invalid selection: {selection!r}.")
    if index >= len(devices):
        raise AudioError("Device selection is out of range.")
    return devices[index]


def configure_interactive():
    tty_file = None
    try:
        try:
            tty_file = open("/dev/tty", "r", encoding="utf-8")
        except OSError:
            tty_file = sys.stdin
            if not tty_file.isatty():
                raise AudioError("No interactive terminal available. Run --configure directly in Terminal.")
        source = AudioSource()
        outputs, inputs = source.devices("output"), source.devices("input")
        if not outputs:
            raise AudioError("No output devices are available. Connect a device and try again.")
        print("\n=== Configure Audio Toggle for macOS ===")
        print("\nOUTPUT DEVICES - use numbers:")
        for index, device in enumerate(outputs):
            print(f"  [{index}] {device.name} ({device.uid})")
        print("\nINPUT DEVICES - use letters or numbers:")
        letters = "ABCDEFGHIJKLMNOPRSTUVWXYZ"
        for index, device in enumerate(inputs):
            label = f"{letters[index]} / {index}" if index < len(letters) else str(index)
            print(f"  [{label}] {device.name} ({device.uid})")
        print("  [-] Leave microphone unchanged (also the default for blank input)")
        print("\nTip: use AirPods output with a Mac/USB microphone to avoid Bluetooth microphone mode.")
        print("Enter q at a device prompt to cancel.\n")
        config = {"schema_version": 2}
        for number, output_key, input_key in (
            (1, "speaker_device", "speaker_input"),
            (2, "headset_output", "headset_input"),
        ):
            output = _select_device(outputs, tty_file, f"Profile {number} output (number): ")
            input_device = _select_device(
                inputs, tty_file, f"Profile {number} input (letter/number, blank = unchanged): ",
                optional=True,
            )
            config[output_key] = output.reference()
            config[input_key] = input_device.reference() if input_device else None
        print("Also switch system alert sounds? (Y/n): ", end="", flush=True)
        config["switch_system_audio"] = read_input_line(tty_file).lower() != "n"
        print("\nYour configuration:")
        for number, output_key, input_key in (
            (1, "speaker_device", "speaker_input"),
            (2, "headset_output", "headset_input"),
        ):
            input_name = config[input_key]["name"] if config[input_key] else "Unchanged"
            print(f"  Profile {number}: {config[output_key]['name']} / {input_name}")
        print("\nSave this configuration? (Y/n): ", end="", flush=True)
        if read_input_line(tty_file).lower() == "n":
            raise ConfigurationCancelled()
        update_config(config)
        print(f"\nConfiguration saved to {CONFIG_FILE}. The running app reloads it on the next toggle.")
        return 0
    except (ConfigurationCancelled, KeyboardInterrupt):
        print("\nConfiguration cancelled.")
        return 0
    except (AudioError, OSError) as error:
        print(f"\nError: {error}")
        return 1
    finally:
        if tty_file is not None and tty_file is not sys.stdin:
            tty_file.close()


def configure_apps_interactive():
    tty_file = None
    try:
        try:
            tty_file = open("/dev/tty", "r", encoding="utf-8")
        except OSError:
            tty_file = sys.stdin
            if not tty_file.isatty():
                raise AudioError("Run --configure-apps directly in an interactive Terminal.")
        config = read_config()
        settings = config.setdefault("managed_apps", {})
        if not isinstance(settings, dict):
            raise AudioError("'managed_apps' must be an object. Fix config.json before continuing.")
        print("\n=== Manage App Audio (macOS, experimental) ===")
        print("Enabled apps follow profile switches, including custom speaker/microphone settings.")
        print("Teams uses Accessibility UI automation, NOT a supported Microsoft routing API.")
        print("It can bring Settings to the front and requires Privacy & Security > Accessibility.")
        print("Only already-running apps are managed. Unsupported layouts produce a warning.")
        print("Other apps remain unmanaged until a dedicated adapter is available.\n")
        changes = {}
        for app_id, app_name in SUPPORTED_APPS.items():
            options = settings.get(app_id, {})
            if not isinstance(options, dict) or not isinstance(options.get("enabled", False), bool):
                raise AudioError(f"Invalid managed-app settings for {app_name}.")
            enabled = options.get("enabled", False)
            print(f"Manage {app_name}? ({'Y/n' if enabled else 'y/N'}, q = cancel): ", end="", flush=True)
            answer = read_input_line(tty_file).lower()
            if answer == "q":
                raise ConfigurationCancelled()
            if answer not in ("", "y", "yes", "n", "no"):
                raise AudioError("Please enter y or n.")
            if answer:
                enabled = answer in ("y", "yes")
            changes[app_id] = {"enabled": enabled}
        update_config({"managed_apps": changes}, validator=managed_app_settings)
        print("\nApp management saved. Use 'Sync Managed Apps Now' to align with current macOS devices,")
        print("or 'Toggle Audio' to apply the next profile. Disable an app here to stop future automation.")
        return 0
    except (ConfigurationCancelled, KeyboardInterrupt):
        print("\nApp configuration cancelled.")
        return 0
    except (AudioError, OSError) as error:
        print(f"\nError: {error}")
        return 1
    finally:
        if tty_file is not None and tty_file is not sys.stdin:
            tty_file.close()


def main():
    if sys.argv[1:] == ["--configure"]:
        return configure_interactive()
    if sys.argv[1:] == ["--configure-apps"]:
        return configure_apps_interactive()
    if sys.argv[1:] == ["--check"]:
        try:
            source = AudioSource()
            print(f"SwitchAudioSource: {source.executable}")
            print(f"Available outputs: {len(source.devices('output'))}")
            return 0
        except AudioError as error:
            print(error, file=sys.stderr)
            return 1
    if sys.argv[1:]:
        print("Usage: audio_toggle_mac.py [--configure | --configure-apps | --check]", file=sys.stderr)
        return 1
    try:
        application = NSApplication.sharedApplication()
        application.setActivationPolicy_(NSApplicationActivationPolicyAccessory)
        AudioToggle().run()
        return 0
    except (AudioError, OSError) as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
