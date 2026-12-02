"""Headless PulseAudio/PipeWire routing and bounded active-stream management."""

import json
import os
import shutil
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

from audio_toggle_core import AudioError, AudioRouter, Device, read_config


def parse_pulse_devices(records, kind, include_monitors=False):
    if not isinstance(records, list):
        raise AudioError("pactl device data must be a JSON array.")
    devices = []
    try:
        for record in records:
            uid = record["name"]
            name = record.get("description") or uid
            index = record["index"]
            if not isinstance(uid, str) or not uid or not isinstance(name, str):
                raise ValueError("missing device name")
            if isinstance(index, bool) or not str(index).isdecimal():
                raise ValueError("invalid device index")
            monitor = (
                uid.endswith(".monitor")
                or record.get("monitor_of_sink") not in (None, "n/a", 4294967295, "4294967295")
                or record.get("properties", {}).get("device.class") == "monitor"
            )
            if kind == "input" and monitor and not include_monitors:
                continue
            devices.append(Device(name, uid, str(index)))
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise AudioError(f"Invalid pactl device data: {error}") from error
    return devices


def parse_pulse_text(text):
    records, current = [], None
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(("Sink #", "Source #", "Sink Input #", "Source Output #")):
            if current is not None:
                records.append(current)
            current = {"index": stripped.rsplit("#", 1)[1]}
        elif current is not None:
            for label, key in (
                ("Name:", "name"), ("Description:", "description"),
                ("Monitor of Sink:", "monitor_of_sink"), ("Sink:", "sink"), ("Source:", "source"),
                ("Client:", "client"),
            ):
                if stripped.startswith(label):
                    current[key] = stripped[len(label):].strip()
                    break
            if stripped == 'device.class = "monitor"':
                current["properties"] = {"device.class": "monitor"}
    if current is not None:
        records.append(current)
    if text.strip() and not records:
        raise AudioError("Cannot parse pactl output. Check your PulseAudio/PipeWire installation.")
    return records


class PulseAudioSource:
    def __init__(self, executable=None, timeout=5, environment=None):
        self.executable = executable or shutil.which("pactl")
        if not self.executable:
            raise AudioError("pactl not found. Install pulseaudio-utils or the distribution's pactl package.")
        self.timeout = timeout
        self.environment = {**os.environ, **(environment or {}), "LC_ALL": "C"}
        self._json_supported = True

    def _run(self, *arguments, deadline=None):
        timeout = self.timeout
        if deadline is not None:
            timeout = min(timeout, deadline - time.monotonic())
            if timeout <= 0:
                raise AudioError("Active-stream synchronization reached its time limit.")
        try:
            return subprocess.run(
                [self.executable, *arguments], capture_output=True, text=True,
                check=True, timeout=timeout, env=self.environment,
            ).stdout
        except subprocess.TimeoutExpired as error:
            raise AudioError("pactl timed out. Check that the user audio server is responding.") from error
        except subprocess.CalledProcessError as error:
            detail = (error.stderr or error.stdout or str(error)).strip()
            raise AudioError(f"pactl failed: {detail}") from error
        except OSError as error:
            raise AudioError(f"Cannot run pactl: {error}") from error

    def records(self, kind, deadline=None):
        if self._json_supported:
            try:
                output = self._run("--format=json", "list", kind, deadline=deadline)
            except AudioError as error:
                message = str(error).lower()
                if not any(value in message for value in ("invalid option", "unrecognized option", "unknown option")):
                    raise
                self._json_supported = False
            else:
                try:
                    records = json.loads(output)
                    if not isinstance(records, list) or not all(isinstance(item, dict) for item in records):
                        raise ValueError("expected an array of objects")
                    return records
                except ValueError as error:
                    raise AudioError(f"Invalid pactl JSON: {error}") from error
        return parse_pulse_text(self._run("list", kind, deadline=deadline))

    def devices(self, kind):
        return parse_pulse_devices(
            self.records("sinks" if kind == "output" else "sources"), kind,
            include_monitors=True,
        )

    def selectable_devices(self, kind):
        return parse_pulse_devices(self.records("sinks" if kind == "output" else "sources"), kind)

    def current(self, kind):
        try:
            uid = self._run("get-default-sink" if kind == "output" else "get-default-source").strip()
        except AudioError as error:
            if not any(value in str(error).lower() for value in ("no valid command", "unknown command", "invalid command")):
                raise
            label = "Default Sink:" if kind == "output" else "Default Source:"
            matches = [
                line[len(label):].strip() for line in self._run("info").splitlines()
                if line.startswith(label)
            ]
            if len(matches) != 1:
                raise AudioError(f"Cannot determine the current {kind} endpoint.") from error
            uid = matches[0]
        matches = [device for device in self.devices(kind) if device.uid == uid]
        if len(matches) != 1:
            raise AudioError(f"Cannot determine the current {kind} endpoint.")
        return matches[0]

    def set_device(self, device, kind):
        self._run("--", "set-default-sink" if kind == "output" else "set-default-source", device.uid)

    def verify(self, device, kind):
        for attempt in range(3):
            if self.current(kind).uid == device.uid:
                return
            if attempt < 2:
                time.sleep(0.1)
        raise AudioError(f"The {kind} endpoint did not switch to {device.name}.")

    def move_streams(self, device, kind):
        stream_kind = "sink-inputs" if kind == "output" else "source-outputs"
        target_key = "sink" if kind == "output" else "source"
        command = "move-sink-input" if kind == "output" else "move-source-output"
        warnings = []
        deadline = time.monotonic() + 5
        try:
            streams = self.records(stream_kind, deadline=deadline)
        except AudioError as error:
            return [str(error)]
        # Server-owned remap/loopback streams must not be rerouted into themselves.
        streams = [
            stream for stream in streams
            if stream.get("client") not in (None, "n/a", 4294967295, "4294967295")
        ]
        if len(streams) > 64:
            warnings.append(f"Only the first 64 {stream_kind} are considered per switch.")
        for stream in streams[:64]:
            index = stream.get("index")
            if isinstance(index, bool) or not str(index).isdecimal():
                warnings.append(f"Invalid {stream_kind} index; stream skipped.")
                continue
            if str(stream.get(target_key)) == device.device_id:
                continue
            failure = None
            try:
                self._run("--", command, str(index), device.uid, deadline=deadline)
            except AudioError as error:
                failure = error
            try:
                current = [
                    record for record in self.records(stream_kind, deadline=deadline)
                    if str(record.get("index")) == str(index)
                ]
                if not current:
                    continue
                if len(current) == 1 and str(current[0].get(target_key)) == device.device_id:
                    continue
                warnings.append(f"{stream_kind} #{index}: {failure or 'move was not confirmed'}")
            except AudioError as error:
                warnings.append(f"Could not verify {stream_kind} #{index}: {error}")
                break
        return warnings


def linux_config(config):
    normalized = {**config, "switch_system_audio": False}
    for key in ("speaker_device", "headset_output", "speaker_input", "headset_input"):
        value = config.get(key)
        if isinstance(value, str) and value:
            normalized[key] = {"name": value, "uid": value}
        elif value not in (None, "") and not (
            isinstance(value, dict)
            and isinstance(value.get("name"), str) and value["name"]
            and isinstance(value.get("uid"), str) and value["uid"]
        ):
            raise AudioError(f"Invalid '{key}' reference. Save a device name and symbolic UID.")
    for key in ("move_playback_streams", "move_recording_streams"):
        if not isinstance(config.get(key, False), bool):
            raise AudioError(f"'{key}' must be true or false.")
    return normalized


class LinuxRouter:
    def __init__(self, source):
        self.source = source
        self.router = AudioRouter(source)

    def toggle(self, config):
        config = linux_config(config)
        profile = self.router.toggle(config)
        warnings = []
        if config.get("move_playback_streams", False):
            warnings.extend(self.source.move_streams(profile.output, "output"))
        if config.get("move_recording_streams", False) and profile.input is not None:
            warnings.extend(self.source.move_streams(profile.input, "input"))
        return profile, warnings


class InstanceLock:
    def __init__(self, path):
        self.path = Path(path)
        self.file = None

    def acquire(self):
        import fcntl
        self.path.parent.mkdir(parents=True, exist_ok=True)
        file = self.path.open("a+", encoding="utf-8")
        try:
            fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            file.close()
            return False
        except OSError:
            file.close()
            raise
        try:
            file.seek(0)
            file.truncate()
            file.write(str(os.getpid()))
            file.flush()
        except OSError:
            file.close()
            raise
        self.file = file
        return True

    def release(self):
        if self.file is not None:
            file, self.file = self.file, None
            file.close()


@contextmanager
def routing_lock():
    import pwd
    try:
        home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    except KeyError as error:
        raise AudioError("Cannot determine the account home for the shared routing lock.") from error
    lock = InstanceLock(home / ".cache" / "audio_toggle" / ".audio_toggle.operation.lock")
    deadline = time.monotonic() + 5
    while not lock.acquire():
        if time.monotonic() >= deadline:
            raise AudioError("Another audio operation is running. Please retry.")
        time.sleep(0.05)
    try:
        yield
    finally:
        lock.release()


def toggle_from_file(router, path):
    with routing_lock():
        return router.toggle(read_config(path))


def profile_message(profile, warnings):
    lines = [
        profile.name, f"Output: {profile.output.name}",
        f"Microphone: {profile.input.name if profile.input else 'Unchanged'}",
    ]
    if warnings:
        lines.insert(0, "Defaults switched; some active streams need attention.")
        lines.extend(warnings)
    return "\n".join(lines)
