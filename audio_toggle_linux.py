#!/usr/bin/env python3
"""Linux tray and headless CLI for verified PulseAudio/PipeWire routing."""

import argparse
import datetime
import signal
import shutil
import subprocess
import sys
import threading
from contextlib import contextmanager
from pathlib import Path

from audio_toggle_core import AudioError, CONFIG_FILE, profiles_from_config, read_config, update_config
from audio_toggle_linux_core import (
    InstanceLock, LinuxRouter, PulseAudioSource, linux_config, profile_message, toggle_from_file,
)

AUDIO_TOGGLE_ID = "AudioToggle-pechavarriaa-CrossPlatformAudioToggle-v1.0"


def load_tray():
    try:
        import gi
        gi.require_version("Gtk", "3.0")
        try:
            gi.require_version("AyatanaAppIndicator3", "0.1")
            from gi.repository import AyatanaAppIndicator3 as Indicator
        except (ValueError, ImportError):
            gi.require_version("AppIndicator3", "0.1")
            from gi.repository import AppIndicator3 as Indicator
        from gi.repository import Gtk, GLib
        return Gtk, GLib, Indicator
    except (ValueError, ImportError) as error:
        raise AudioError(
            "The tray requires GTK3, python3-gi, and AyatanaAppIndicator3 or AppIndicator3. "
            "Use the Linux installer/system Python. Headless CLI modes do not require GTK."
        ) from error


def choose_device(devices, value, optional=False):
    value = value.strip()
    if value.lower() == "q":
        raise KeyboardInterrupt
    if optional and value in ("", "-"):
        return None
    if value.isdecimal():
        index = int(value)
    elif optional and len(value) == 1 and value.upper() in "ABCDEFGHIJKLMNOPRSTUVWXYZ":
        index = "ABCDEFGHIJKLMNOPRSTUVWXYZ".index(value.upper())
    else:
        raise AudioError("Use a displayed device number or microphone letter; q cancels.")
    if index >= len(devices):
        raise AudioError("Device choice is out of range.")
    return devices[index].reference()


def configure_interactive(source, path, read=input):
    outputs = source.selectable_devices("output")
    inputs = source.selectable_devices("input")
    if not outputs:
        raise AudioError("No audio outputs are available.")
    print("Outputs (numbers):")
    for index, device in enumerate(outputs):
        print(f"  [{index}] {device.name} ({device.uid})")
    print("Microphones (letters or numbers; blank/- leaves unchanged):")
    letters = "ABCDEFGHIJKLMNOPRSTUVWXYZ"
    for index, device in enumerate(inputs):
        label = f"{letters[index]}/{index}" if index < len(letters) else str(index)
        print(f"  [{label}] {device.name} ({device.uid})")
    changes = {}
    for name, output_key, input_key in (
        ("Desktop", "speaker_device", "speaker_input"),
        ("Headset", "headset_output", "headset_input"),
    ):
        changes[output_key] = choose_device(outputs, read(f"{name} output: "))
        changes[input_key] = choose_device(inputs, read(f"{name} microphone: "), optional=True)
    if read("Save these device choices? [y/N]: ").strip().lower() not in ("y", "yes"):
        print("Configuration cancelled.")
        return
    update_config(changes, path, validator=lambda config: profiles_from_config(linux_config(config)))
    print("Configuration saved. Active-stream movement settings were preserved.")


class AudioToggle:
    def __init__(self, path):
        self.path = Path(path)
        self.lock = InstanceLock(self.path.parent / ".audio_toggle.lock")
        if not self.lock.acquire():
            raise AudioError("Audio Toggle is already running for this configuration directory.")
        try:
            self.Gtk, self.GLib, indicator = load_tray()
            self.source = PulseAudioSource()
            self.router = LinuxRouter(self.source)
            self.busy = False
            self.quitting = False
            self.dialog = None
            self.actions = []
            self.indicator = indicator.Indicator.new(
                "audio-toggle", "audio-volume-high-symbolic",
                indicator.IndicatorCategory.APPLICATION_STATUS,
            )
            self.indicator.set_status(indicator.IndicatorStatus.ACTIVE)
            menu = self.Gtk.Menu()
            self.status = self.Gtk.MenuItem(label="Ready")
            self.status.set_sensitive(False)
            menu.append(self.status)
            for label, callback in (
                ("Toggle Audio", self.toggle_audio), ("Configure Devices...", self.configure_devices),
            ):
                item = self.Gtk.MenuItem(label=label)
                item.connect("activate", callback)
                menu.append(item)
                self.actions.append(item)
            item = self.Gtk.MenuItem(label="Quit")
            item.connect("activate", self.request_quit)
            menu.append(item)
            menu.show_all()
            self.indicator.set_menu(menu)
            for number in (signal.SIGINT, signal.SIGTERM):
                self.GLib.unix_signal_add(self.GLib.PRIORITY_DEFAULT, number, self.request_quit)
        except BaseException:
            self.lock.release()
            raise

    def _log(self, message):
        print(message, flush=True)
        try:
            with (self.path.parent / "audio_toggle.log").open("a", encoding="utf-8") as file:
                file.write(f"{datetime.datetime.now().isoformat(timespec='seconds')} {message}\n")
        except OSError as error:
            print(f"Cannot write Audio Toggle log: {error}", file=sys.stderr)

    def _notice(self, message):
        self.status.set_label(message.splitlines()[0][:100])
        executable = shutil.which("notify-send")
        if executable:
            def notify():
                try:
                    subprocess.run(
                        [executable, "--app-name=Audio Toggle", "--", "Audio Toggle", message],
                        timeout=2, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    )
                except (OSError, subprocess.TimeoutExpired):
                    pass
            threading.Thread(target=notify, daemon=True).start()

    def _start(self, job, callback=None):
        if self.busy or self.quitting:
            return
        self.busy = True
        self.status.set_label("Working...")
        for item in self.actions:
            item.set_sensitive(False)

        def work():
            result, error = None, None
            try:
                result = job()
            except Exception as failure:
                error = str(failure)
            self.GLib.idle_add(self._complete, result, error, callback)
        threading.Thread(target=work, daemon=True).start()

    def _complete(self, result, error, callback):
        self.busy = False
        for item in self.actions:
            item.set_sensitive(not self.quitting)
        message = error or (result or {}).get("message", "Device lookup completed.")
        self._log(message)
        if self.quitting:
            self._quit()
        elif error:
            self._notice(f"Operation failed: {error}")
        elif callback:
            callback(result)
        else:
            self._notice(message)
        return False

    def toggle_audio(self, *_):
        def toggle():
            profile, warnings = toggle_from_file(self.router, self.path)
            return {"message": profile_message(profile, warnings)}
        self._start(toggle)

    def configure_devices(self, *_):
        def devices():
            config = read_config(self.path)
            linux_config(config)
            return {
                "outputs": self.source.selectable_devices("output"),
                "inputs": self.source.selectable_devices("input"), "config": config,
            }
        self._start(devices, self._configuration_dialog)

    def _configuration_dialog(self, result):
        Gtk = self.Gtk
        outputs, inputs, config = result["outputs"], result["inputs"], result["config"]
        if not outputs:
            self._notice("No audio outputs are available.")
            return
        dialog = Gtk.Dialog(title="Audio Toggle - Configure Devices")
        self.dialog = dialog
        self.status.set_label("Configuring...")
        for item in self.actions:
            item.set_sensitive(False)
        dialog.add_buttons(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL, Gtk.STOCK_SAVE, Gtk.ResponseType.OK)
        dialog.set_modal(True)
        grid = Gtk.Grid(column_spacing=12, row_spacing=10, margin=15)
        dialog.get_content_area().add(grid)
        choices = {}
        normalized = linux_config(config)
        for row, (label, key, devices, optional) in enumerate((
            ("Desktop output", "speaker_device", outputs, False),
            ("Desktop microphone", "speaker_input", inputs, True),
            ("Headset output", "headset_output", outputs, False),
            ("Headset microphone", "headset_input", inputs, True),
        )):
            combo = Gtk.ComboBoxText()
            if optional:
                combo.append("", "Leave unchanged")
            for device in devices:
                combo.append(device.uid, f"{device.name} ({device.uid})")
            reference = normalized.get(key)
            uid = reference.get("uid", "") if isinstance(reference, dict) else ""
            if uid:
                if not any(device.uid == uid for device in devices):
                    combo.append(uid, f"{reference['name']} (unavailable)")
                combo.set_active_id(uid)
            elif optional:
                combo.set_active_id("")
            else:
                combo.set_active(-1)
            grid.attach(Gtk.Label(label=label, xalign=0), 0, row, 1, 1)
            grid.attach(combo, 1, row, 1, 1)
            choices[key] = (combo, devices, optional)
        flags = {}
        for row, (key, label) in enumerate((
            ("move_playback_streams", "Also move active playback streams (best effort)"),
            ("move_recording_streams", "Also move active recordings/calls to the selected microphone"),
        ), start=4):
            item = Gtk.CheckButton(label=label)
            item.set_active(config.get(key, False))
            grid.attach(item, 0, row, 2, 1)
            flags[key] = item
        grid.attach(Gtk.Label(
            label="Stream movement is off by default. Apps may override it.\n"
                  "Recording movement can change a live call's microphone.",
            xalign=0,
        ), 0, 6, 2, 1)
        dialog.show_all()
        changes = {}
        try:
            response = dialog.run()
            if response == Gtk.ResponseType.OK and not self.quitting:
                changes = {
                    key: item.get_active() for key, item in flags.items()
                    if item.get_active() != config.get(key, False)
                }
                for key, (combo, devices, optional) in choices.items():
                    uid = combo.get_active_id()
                    if not uid and not optional:
                        raise AudioError("Select both output devices before saving.")
                    reference = next(
                        (device.reference() for device in devices if device.uid == uid),
                        normalized.get(key) if uid else None,
                    )
                    if reference != normalized.get(key):
                        changes[key] = reference
        except AudioError as error:
            changes = {}
            self._log(str(error))
            self._notice(str(error))
        finally:
            dialog.destroy()
            self.dialog = None
            for item in self.actions:
                item.set_sensitive(not self.quitting)
            if not self.quitting:
                self.status.set_label("Ready")
            elif not self.busy:
                self._quit()
        if changes and not self.quitting:
            def save():
                update_config(
                    changes, self.path,
                    validator=lambda value: profiles_from_config(linux_config(value)),
                )
                return {"message": "Configuration saved."}
            self._start(save)

    def request_quit(self, *_):
        self.quitting = True
        if self.dialog is not None:
            self.dialog.response(self.Gtk.ResponseType.CANCEL)
            return False
        if self.busy:
            self.status.set_label("Waiting for the audio operation before quitting...")
        else:
            self._quit()
        return False

    def _quit(self):
        self.lock.release()
        self.Gtk.main_quit()

    def run(self):
        try:
            self._log("Audio Toggle tray ready.")
            self.Gtk.main()
        finally:
            self.lock.release()


@contextmanager
def finish_before_quit():
    previous = {}
    try:
        for number in (signal.SIGINT, signal.SIGTERM):
            previous[number] = signal.signal(number, lambda *_: None)
        yield
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--configure", action="store_true", help="configure devices without GTK")
    group.add_argument("--check", action="store_true", help="check the audio server without GTK")
    group.add_argument("--toggle", action="store_true", help="switch once without GTK")
    parser.add_argument("--config", type=Path, default=CONFIG_FILE)
    parser.add_argument("--last-profile", type=int, choices=(0, 1))
    args = parser.parse_args(argv)
    try:
        if args.configure:
            source = PulseAudioSource()
            if sys.stdin.isatty():
                configure_interactive(source, args.config)
            else:
                try:
                    terminal = open("/dev/tty", encoding="utf-8")
                except OSError as error:
                    raise AudioError("Configuration needs an interactive terminal.") from error
                with terminal:
                    def read(prompt):
                        print(prompt, end="", flush=True)
                        line = terminal.readline()
                        if not line:
                            raise EOFError
                        return line.rstrip("\n")
                    configure_interactive(source, args.config, read)
        elif args.check:
            source = PulseAudioSource()
            print(source._run("info").strip())
            print(f"Selectable outputs: {len(source.selectable_devices('output'))}")
            print(f"Selectable microphones: {len(source.selectable_devices('input'))}")
        elif args.toggle:
            router = LinuxRouter(PulseAudioSource())
            router.router.last_profile = args.last_profile
            if args.last_profile is not None:
                router.router.previous_profiles = profiles_from_config(linux_config(read_config(args.config)))
            with finish_before_quit():
                profile, warnings = toggle_from_file(router, args.config)
            print(profile_message(profile, warnings))
            return 2 if warnings else 0
        else:
            AudioToggle(args.config).run()
        return 0
    except (KeyboardInterrupt, EOFError):
        print("Configuration cancelled; no changes saved.", file=sys.stderr)
        return 1
    except (AudioError, OSError) as error:
        print(f"Audio Toggle: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
