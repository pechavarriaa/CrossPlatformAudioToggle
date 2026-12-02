"""Audio routing and configuration shared by the macOS UI and CLI."""

import errno
import json
import os
import shutil
import subprocess
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path


CONFIG_DIR = Path.home() / ".config" / "audio_toggle"
CONFIG_FILE = CONFIG_DIR / "config.json"
RUNTIME_FILE = CONFIG_DIR / "runtime.json"


class AudioError(Exception):
    pass


@dataclass(frozen=True)
class Device:
    name: str
    uid: str
    device_id: str = ""

    def reference(self):
        return {"name": self.name, "uid": self.uid}


@dataclass(frozen=True)
class Profile:
    name: str
    output: Device
    input: Device | None


def read_config(path=CONFIG_FILE):
    try:
        with Path(path).open(encoding="utf-8") as file:
            config = json.load(file)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise AudioError(f"Cannot read configuration: {error}") from error
    if not isinstance(config, dict):
        raise AudioError("Configuration must be a JSON object.")
    return config


def write_config(config, path=CONFIG_FILE):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as file:
            temporary = Path(file.name)
            json.dump(config, file, indent=2, ensure_ascii=False)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


@contextmanager
def _config_lock(path, timeout):
    # Keep one inode so concurrent saves always contend on the same lock.
    with path.with_name(f".{path.name}.lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0, os.SEEK_END)
            if lock.tell() == 0:
                lock.write(b"\0")
                lock.flush()

            def acquire():
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)

            def release():
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            def acquire():
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

            def release():
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

        deadline = time.monotonic() + timeout
        while True:
            try:
                acquire()
                break
            except OSError as error:
                if error.errno not in (errno.EACCES, errno.EAGAIN):
                    raise
                if time.monotonic() >= deadline:
                    raise AudioError("Another configuration save is in progress. Please retry.") from error
                time.sleep(0.05)
        try:
            yield
        finally:
            release()


def update_config(changes, path=CONFIG_FILE, validator=None, lock_timeout=5):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    def merge(current, updates):
        for key, value in updates.items():
            if isinstance(value, dict) and isinstance(current.get(key), dict):
                merge(current[key], value)
            else:
                current[key] = value

    with _config_lock(path, lock_timeout):
        current = read_config(path)
        merge(current, changes)
        if validator is not None:
            validator(current)
        write_config(current, path)
    return current


def _reference(value):
    if value is None or value == "":
        return None
    if isinstance(value, str):
        return Device(value, "")
    if isinstance(value, dict):
        name, uid = value.get("name"), value.get("uid")
        if isinstance(name, str) and name and isinstance(uid, str) and uid:
            return Device(name, uid)
    raise AudioError("Invalid device configuration. Please configure devices again.")


def profiles_from_config(config):
    profiles = [
        Profile(
            "Profile 1 (Desktop)", _reference(config.get("speaker_device")),
            _reference(config.get("speaker_input")),
        ),
        Profile(
            "Profile 2 (Headset)", _reference(config.get("headset_output")),
            _reference(config.get("headset_input")),
        ),
    ]
    if any(profile.output is None for profile in profiles):
        raise AudioError("Please use 'Configure Devices...' to select both outputs.")
    if not isinstance(config.get("switch_system_audio", True), bool):
        raise AudioError("'switch_system_audio' must be true or false.")
    return profiles


def resolve_audio_source(runtime_file=RUNTIME_FILE):
    candidates = []
    try:
        runtime = read_config(runtime_file)
        configured = runtime.get("switch_audio_source")
        if isinstance(configured, str) and configured:
            candidates.append(configured)
    except AudioError:
        pass
    candidates.extend([
        shutil.which("SwitchAudioSource"),
        "/opt/homebrew/bin/SwitchAudioSource",
        "/usr/local/bin/SwitchAudioSource",
    ])
    for candidate in candidates:
        if (
            candidate and Path(candidate).is_absolute() and Path(candidate).is_file()
            and os.access(candidate, os.X_OK)
        ):
            return str(candidate)
    raise AudioError("SwitchAudioSource not found. Run the macOS installer again.")


def parse_devices(output):
    if not output.strip():
        return []
    try:
        try:
            records = json.loads(output)
        except json.JSONDecodeError:
            # SwitchAudioSource emits one JSON object per line, not an array.
            records = [json.loads(line) for line in output.splitlines() if line.strip()]
        if isinstance(records, dict):
            records = [records]
        if not isinstance(records, list):
            raise ValueError("expected device objects")
        devices = []
        for record in records:
            name, uid, device_id = record["name"], record["uid"], str(record["id"])
            if not isinstance(name, str) or not name or not isinstance(uid, str) or not uid:
                raise ValueError("missing device name or UID")
            if not device_id.isdecimal() or int(device_id) <= 0:
                raise ValueError("invalid device ID")
            devices.append(Device(name, uid, device_id))
        return devices
    except (ValueError, KeyError, TypeError) as error:
        raise AudioError(f"Invalid SwitchAudioSource device data: {error}") from error


class AudioSource:
    def __init__(self, executable=None, timeout=5):
        self.executable = executable or resolve_audio_source()
        self.timeout = timeout

    def _run(self, *arguments):
        try:
            result = subprocess.run(
                [self.executable, *arguments], capture_output=True, text=True,
                check=True, timeout=self.timeout,
            )
            return result.stdout
        except subprocess.TimeoutExpired as error:
            raise AudioError("Audio device operation timed out. Please try again.") from error
        except subprocess.CalledProcessError as error:
            detail = (error.stderr or error.stdout or str(error)).strip()
            raise AudioError(f"Audio device operation failed: {detail}") from error
        except OSError as error:
            raise AudioError(f"Cannot run SwitchAudioSource: {error}") from error

    def devices(self, device_type):
        return parse_devices(self._run("-a", "-t", device_type, "-f", "json"))

    def current(self, device_type):
        devices = parse_devices(self._run("-c", "-t", device_type, "-f", "json"))
        if len(devices) != 1:
            raise AudioError(f"Cannot determine the current {device_type} device.")
        return devices[0]

    def set_device(self, device, device_type):
        # Resolve persistent UIDs to runtime IDs; upstream's -u uses substring matching.
        self._run("-i", device.device_id, "-t", device_type)

    def verify(self, device, device_type):
        for attempt in range(3):
            if self.current(device_type).uid == device.uid:
                return
            if attempt < 2:
                time.sleep(0.2)
        raise AudioError(f"The {device_type} device did not switch to {device.name}.")


def resolve_device(reference, devices):
    matches = [
        device for device in devices
        if (device.uid == reference.uid if reference.uid else device.name == reference.name)
    ]
    if not matches:
        raise AudioError(f"'{reference.name}' is unavailable. Reconnect it or configure devices again.")
    if len(matches) != 1:
        raise AudioError(f"'{reference.name}' is ambiguous. Configure devices again to save its UID.")
    return matches[0]


def _matches(reference, device):
    return device is not None and (
        reference.uid == device.uid if reference.uid else reference.name == device.name
    )


def choose_profile(profiles, output, input_device, last_profile=None):
    def identity(reference):
        return (reference.uid or reference.name) if reference else None

    if all(
        identity(getattr(profiles[0], field)) == identity(getattr(profiles[1], field))
        for field in ("output", "input")
    ):
        raise AudioError("Both profiles are identical. Configure different outputs or inputs.")
    matches = [
        index for index, profile in enumerate(profiles)
        if _matches(profile.output, output)
        and (profile.input is None or _matches(profile.input, input_device))
    ]
    if matches:
        if last_profile in matches:
            return 1 - last_profile
        active = max(matches, key=lambda index: profiles[index].input is not None)
        return 1 - active
    output_matches = [
        index for index, profile in enumerate(profiles) if _matches(profile.output, output)
    ]
    if len(output_matches) == 1:
        return 1 - output_matches[0]
    return 0


class AudioRouter:
    def __init__(self, source):
        self.source = source
        self.last_profile = None
        self.previous_profiles = None

    def toggle(self, config):
        profiles = profiles_from_config(config)
        if profiles != self.previous_profiles:
            self.last_profile = None
        outputs = self.source.devices("output")
        needs_input = any(profile.input is not None for profile in profiles)
        inputs = self.source.devices("input") if needs_input else []
        current_output = self.source.current("output")
        current_input = self.source.current("input") if inputs else None
        target_index = choose_profile(profiles, current_output, current_input, self.last_profile)
        profile = profiles[target_index]
        output = resolve_device(profile.output, outputs)
        input_device = resolve_device(profile.input, inputs) if profile.input else None
        targets = {"output": output}
        previous = {"output": current_output}
        if config.get("switch_system_audio", True):
            targets["system"] = output
            previous["system"] = self.source.current("system")
        if input_device:
            targets["input"] = input_device
            previous["input"] = current_input
        try:
            for kind, device in targets.items():
                if previous[kind].uid != device.uid:
                    self.source.set_device(device, kind)
            for kind, device in targets.items():
                self.source.verify(device, kind)
        except AudioError as error:
            rollback_errors = []
            for kind, device in reversed(list(previous.items())):
                try:
                    try:
                        current = self.source.current(kind)
                    except AudioError:
                        current = None
                    if current is None or current.uid != device.uid:
                        available = self.source.devices("input" if kind == "input" else "output")
                        self.source.set_device(resolve_device(device, available), kind)
                except AudioError as rollback_error:
                    rollback_errors.append(str(rollback_error))
            for kind, device in previous.items():
                try:
                    self.source.verify(device, kind)
                except AudioError as rollback_error:
                    rollback_errors.append(str(rollback_error))
            detail = (
                "Could not fully restore routing: " + "; ".join(rollback_errors)
                if rollback_errors else "Previous routing restored."
            )
            raise AudioError(f"{error} {detail}") from error
        self.previous_profiles = profiles
        self.last_profile = target_index
        return Profile(profile.name, output, input_device)
