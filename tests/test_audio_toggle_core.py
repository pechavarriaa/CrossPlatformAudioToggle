import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from audio_toggle_core import (
    AudioError, AudioRouter, AudioSource, Device, Profile, choose_profile,
    parse_devices, profiles_from_config, read_config, resolve_audio_source,
    resolve_device, update_config, write_config,
)


DESKTOP = Device("Speakers", "desktop", "1")
HEADSET = Device("Headphones", "headset", "2")
MIC = Device("Microphone", "mic", "3")
HEADSET_MIC = Device("Headphones Mic", "headset-mic", "4")


def configuration(first_input=MIC, second_input=HEADSET_MIC):
    return {
        "speaker_device": DESKTOP.reference(),
        "headset_output": HEADSET.reference(),
        "speaker_input": first_input.reference() if first_input else None,
        "headset_input": second_input.reference() if second_input else None,
    }


class FakeSource:
    def __init__(self):
        self.available = {"output": [DESKTOP, HEADSET], "input": [MIC, HEADSET_MIC]}
        self.state = {"output": DESKTOP, "system": DESKTOP, "input": MIC}
        self.calls = []
        self.fail_input = False
        self.ignore_output = False

    def devices(self, kind):
        return self.available[kind]

    def current(self, kind):
        return self.state[kind]

    def set_device(self, device, kind):
        self.calls.append((kind, device))
        if kind == "input" and device.uid == HEADSET_MIC.uid and self.fail_input:
            self.state[kind] = device
            raise AudioError("Microphone disconnected during switch.")
        if not (kind == "output" and self.ignore_output):
            self.state[kind] = device

    def verify(self, device, kind):
        if self.state[kind].uid != device.uid:
            raise AudioError(f"Incorrect {kind} route.")


class DeviceTests(unittest.TestCase):
    def test_upstream_json_lines_and_array_formats(self):
        records = [
            {"name": device.name, "uid": device.uid, "id": device.device_id}
            for device in (DESKTOP, HEADSET)
        ]
        for data in ("\n".join(map(json.dumps, records)), json.dumps(records)):
            with self.subTest(data=data):
                self.assertEqual(parse_devices(data), [DESKTOP, HEADSET])
        self.assertEqual(parse_devices(json.dumps(records[0])), [DESKTOP])
        self.assertEqual(parse_devices(" \n"), [])

    def test_malformed_device_data_has_actionable_error(self):
        for data in ('{"name":"broken"}', '[null]', '{"name":"X","uid":"u","id":"oops"}'):
            with self.subTest(data=data), self.assertRaises(AudioError):
                parse_devices(data)

    def test_uid_survives_rename_and_disambiguates_identical_names(self):
        renamed = Device("New name", HEADSET.uid, "20")
        duplicate = Device(HEADSET.name, "other-headset", "21")
        self.assertEqual(resolve_device(HEADSET, [duplicate, renamed]), renamed)
        with self.assertRaisesRegex(AudioError, "ambiguous"):
            resolve_device(Device("Same", ""), [Device("Same", "a"), Device("Same", "b")])

    def test_uid_never_falls_back_to_another_device_with_the_same_name(self):
        with self.assertRaisesRegex(AudioError, "unavailable"):
            resolve_device(HEADSET, [Device(HEADSET.name, "unrelated", "9")])

    def test_selects_resolved_id_not_upstream_uid_substring(self):
        source = AudioSource("/tool/SwitchAudioSource")
        with patch("audio_toggle_core.subprocess.run") as run:
            source.set_device(HEADSET, "output")
        self.assertEqual(run.call_args.args[0], [source.executable, "-i", "2", "-t", "output"])
        self.assertEqual(run.call_args.kwargs["timeout"], 5)

    def test_timeout_and_process_error_are_reported(self):
        source = AudioSource("/tool/SwitchAudioSource")
        for error in (
            subprocess.TimeoutExpired("audio", 5),
            subprocess.CalledProcessError(1, "audio", stderr="device unavailable"),
        ):
            with self.subTest(error=error):
                with patch("audio_toggle_core.subprocess.run", side_effect=error):
                    with self.assertRaises(AudioError):
                        source.devices("output")

    def test_verification_allows_a_bounded_settling_period(self):
        source = AudioSource("/tool/SwitchAudioSource")
        with patch.object(source, "current", side_effect=[DESKTOP, DESKTOP, HEADSET]) as current:
            with patch("audio_toggle_core.time.sleep"):
                source.verify(HEADSET, "output")
        self.assertEqual(current.call_count, 3)

    def test_persisted_executable_works_without_a_login_shell_path(self):
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "custom audio tool"
            executable.touch()
            executable.chmod(0o755)
            runtime = Path(directory) / "runtime.json"
            write_config({"switch_audio_source": str(executable)}, runtime)
            with patch("audio_toggle_core.shutil.which", return_value=None):
                self.assertEqual(resolve_audio_source(runtime), str(executable))

    def test_stale_persisted_executable_falls_back_to_discovery(self):
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "SwitchAudioSource"
            executable.touch()
            executable.chmod(0o755)
            runtime = Path(directory) / "runtime.json"
            write_config({"switch_audio_source": str(Path(directory) / "missing")}, runtime)
            with patch("audio_toggle_core.shutil.which", return_value=str(executable)):
                self.assertEqual(resolve_audio_source(runtime), str(executable))


class ProfileTests(unittest.TestCase):
    def test_legacy_names_and_empty_microphones_remain_readable(self):
        profiles = profiles_from_config({
            "speaker_device": "Speakers", "headset_output": "Headphones",
            "speaker_input": "", "headset_input": "",
        })
        self.assertEqual(profiles[0].output, Device("Speakers", ""))
        self.assertIsNone(profiles[1].input)

    def test_shared_output_alternates_using_the_microphone(self):
        profiles = [Profile("One", HEADSET, MIC), Profile("Two", HEADSET, HEADSET_MIC)]
        self.assertEqual(choose_profile(profiles, HEADSET, MIC), 1)
        self.assertEqual(choose_profile(profiles, HEADSET, HEADSET_MIC), 0)

    def test_unchanged_input_profile_can_alternate_with_a_specific_microphone(self):
        profiles = [Profile("One", HEADSET, None), Profile("Two", HEADSET, MIC)]
        self.assertEqual(choose_profile(profiles, HEADSET, MIC), 0)
        self.assertEqual(choose_profile(profiles, HEADSET, MIC, last_profile=0), 1)

    def test_external_output_change_overrides_last_selected_profile(self):
        profiles = profiles_from_config(configuration())
        self.assertEqual(choose_profile(profiles, DESKTOP, MIC, last_profile=1), 1)

    def test_identical_profiles_are_rejected(self):
        profiles = [Profile("One", HEADSET, None), Profile("Two", HEADSET, None)]
        with self.assertRaisesRegex(AudioError, "identical"):
            choose_profile(profiles, HEADSET, MIC)

    def test_invalid_configuration_does_not_silently_reset_profiles(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            for data in ('{"broken"', "[]"):
                path.write_text(data, encoding="utf-8")
                with self.subTest(data=data), self.assertRaises(AudioError):
                    read_config(path)

    def test_failed_atomic_save_preserves_previous_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            write_config(configuration(), path)
            with patch("audio_toggle_core.os.replace", side_effect=OSError("disk error")):
                with self.assertRaises(OSError):
                    write_config({"replacement": True}, path)
            self.assertEqual(read_config(path), configuration())
            self.assertEqual(list(path.parent.iterdir()), [path])


class ConfigurationUpdateTests(unittest.TestCase):
    def test_invalid_fresh_config_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text('{"broken"', encoding="utf-8")
            with self.assertRaises(AudioError):
                update_config({"managed_apps": {}}, path)
            self.assertEqual(path.read_text(encoding="utf-8"), '{"broken"')

    def test_failed_validation_does_not_save_and_releases_the_save_lock(self):
        def reject(config):
            raise AudioError("Invalid app settings")

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            write_config({"untouched": True}, path)
            with self.assertRaisesRegex(AudioError, "Invalid app settings"):
                update_config({"managed_apps": {}}, path, validator=reject)
            self.assertEqual(read_config(path), {"untouched": True})
            update_config({"saved": True}, path, lock_timeout=0)
            self.assertEqual(read_config(path), {"untouched": True, "saved": True})

    def test_simultaneous_processes_merge_instead_of_losing_each_others_updates(self):
        worker = """
import sys
import time
from pathlib import Path
root, path, key, ready, start = sys.argv[1:]
sys.path.insert(0, root)
import audio_toggle_core as core
read = core.read_config
def slow_read(path):
    config = read(path)
    time.sleep(0.2)
    return config
core.read_config = slow_read
Path(ready).touch()
deadline = time.monotonic() + 10
while not Path(start).exists():
    if time.monotonic() >= deadline:
        raise RuntimeError("Parent did not release save barrier")
    time.sleep(0.01)
core.update_config({key: True}, path)
"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            start = Path(directory) / "start"
            write_config({"existing": True}, path)
            processes, ready_files = [], []
            try:
                for key in ("profiles_saved", "apps_saved"):
                    ready = Path(directory) / key
                    ready_files.append(ready)
                    processes.append(subprocess.Popen(
                        [sys.executable, "-c", worker, str(Path(__file__).resolve().parents[1]),
                         str(path), key, str(ready), str(start)],
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                    ))
                deadline = time.monotonic() + 10
                while not all(ready.exists() for ready in ready_files):
                    self.assertTrue(all(process.poll() is None for process in processes))
                    self.assertLess(time.monotonic(), deadline, "Child processes did not reach save barrier")
                    time.sleep(0.01)
                start.touch()
                for process in processes:
                    output, error = process.communicate(timeout=10)
                    self.assertEqual(process.returncode, 0, output + error)
            finally:
                for process in processes:
                    if process.poll() is None:
                        process.kill()
                    process.communicate()
            self.assertEqual(read_config(path), {
                "existing": True, "profiles_saved": True, "apps_saved": True,
            })


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.source = FakeSource()
        self.router = AudioRouter(self.source)

    def test_switches_both_routes_and_alert_sounds(self):
        result = self.router.toggle(configuration())
        self.assertEqual(result.output, HEADSET)
        self.assertEqual(self.source.state, {
            "output": HEADSET, "system": HEADSET, "input": HEADSET_MIC,
        })
        self.router.toggle(configuration())
        self.assertEqual(self.source.state["output"], DESKTOP)
        self.assertEqual(self.source.state["input"], MIC)

    def test_output_only_setup_does_not_query_or_set_a_microphone(self):
        self.source.available["input"] = []
        del self.source.state["input"]
        result = self.router.toggle(configuration(None, None))
        self.assertIsNone(result.input)
        self.assertEqual(self.source.state["output"], HEADSET)
        self.assertNotIn("input", [kind for kind, device in self.source.calls])

    def test_alert_sounds_can_remain_unchanged(self):
        config = configuration()
        config["switch_system_audio"] = False
        self.router.toggle(config)
        self.assertEqual(self.source.state["system"], DESKTOP)
        self.assertNotIn("system", [kind for kind, device in self.source.calls])

    def test_disconnected_microphone_prevents_any_partial_switch(self):
        self.source.available["input"] = [MIC]
        with self.assertRaisesRegex(AudioError, "unavailable"):
            self.router.toggle(configuration())
        self.assertEqual(self.source.calls, [])

    def test_can_switch_away_from_a_disconnected_profile(self):
        self.source.available["input"] = [HEADSET_MIC]
        self.source.state["input"] = HEADSET_MIC
        self.router.toggle(configuration())
        self.assertEqual(self.source.state["output"], HEADSET)

    def test_partial_failure_restores_output_input_and_system_routes(self):
        self.source.fail_input = True
        with self.assertRaisesRegex(AudioError, "Previous routing restored"):
            self.router.toggle(configuration())
        self.assertEqual(self.source.state, {"output": DESKTOP, "system": DESKTOP, "input": MIC})
        self.assertIsNone(self.router.last_profile)

    def test_successful_command_with_wrong_readback_is_not_reported_as_success(self):
        self.source.ignore_output = True
        with self.assertRaisesRegex(AudioError, "Incorrect output route"):
            self.router.toggle(configuration())
        self.assertEqual(self.source.state["system"], DESKTOP)

    def test_rollback_refreshes_runtime_ids_after_devices_reappear(self):
        new_desktop = Device(DESKTOP.name, DESKTOP.uid, "101")
        original_set = self.source.set_device

        def set_and_disconnect(device, kind):
            if kind == "input" and device.uid == HEADSET_MIC.uid:
                self.source.available["output"] = [new_desktop, HEADSET]
                raise AudioError("Input failed.")
            original_set(device, kind)

        with patch.object(self.source, "set_device", side_effect=set_and_disconnect):
            with self.assertRaisesRegex(AudioError, "Previous routing restored"):
                self.router.toggle(configuration())
        self.assertIn(("output", new_desktop), self.source.calls)

    def test_rollback_failure_warns_that_manual_attention_is_needed(self):
        original_set = self.source.set_device

        def fail_input_and_restore(device, kind):
            if kind == "input" or (device.uid == DESKTOP.uid and self.source.calls):
                raise AudioError("Device disconnected.")
            original_set(device, kind)

        with patch.object(self.source, "set_device", side_effect=fail_input_and_restore):
            with self.assertRaisesRegex(AudioError, "Could not fully restore routing"):
                self.router.toggle(configuration())

    def test_devices_are_rediscovered_after_disconnect_and_reconnection(self):
        self.source.available["output"] = [DESKTOP]
        with self.assertRaises(AudioError):
            self.router.toggle(configuration())
        reconnected = Device(HEADSET.name, HEADSET.uid, "200")
        self.source.available["output"].append(reconnected)
        self.router.toggle(configuration())
        self.assertEqual(self.source.state["output"], reconnected)


if __name__ == "__main__":
    unittest.main()
