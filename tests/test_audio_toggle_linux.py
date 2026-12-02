import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from audio_toggle_core import AudioError, Device, read_config, write_config
from audio_toggle_linux import AudioToggle, choose_device, configure_interactive, main
from audio_toggle_linux_core import (
    InstanceLock, LinuxRouter, PulseAudioSource, linux_config, parse_pulse_devices,
    parse_pulse_text, routing_lock, toggle_from_file,
)
from audio_toggle_linux_lifecycle import desktop_entry, python_script
from tests.test_audio_toggle_core import DESKTOP, HEADSET, MIC, HEADSET_MIC, FakeSource, configuration


class LinuxRoutingTests(unittest.TestCase):
    def test_legacy_linux_strings_are_symbolic_ids_not_friendly_names(self):
        source = FakeSource()
        source.available["output"] = [
            Device("Renamed desktop", DESKTOP.uid, "10"), HEADSET,
            Device(HEADSET.uid, "a-different-endpoint", "99"),
        ]
        router = LinuxRouter(source)
        profile, warnings = router.toggle({
            "speaker_device": DESKTOP.uid, "headset_output": HEADSET.uid,
        })
        self.assertEqual(profile.output, HEADSET)
        self.assertEqual(warnings, [])
        self.assertEqual(source.calls, [("output", HEADSET)])

    def test_output_only_profiles_do_not_query_or_set_microphones(self):
        source = FakeSource()
        source.available.pop("input")
        source.state.pop("input")
        source.state.pop("system")
        router = LinuxRouter(source)
        source.move_streams = Mock(return_value=[])
        router.toggle({**configuration(None, None), "move_recording_streams": True})
        self.assertEqual(source.calls, [("output", HEADSET)])
        source.move_streams.assert_not_called()

    def test_shared_outputs_alternate_using_microphones(self):
        source = FakeSource()
        config = {**configuration(), "headset_output": DESKTOP.reference()}
        router = LinuxRouter(source)
        self.assertEqual(router.toggle(config)[0].input, HEADSET_MIC)
        self.assertEqual(router.toggle(config)[0].input, MIC)

    def test_stream_flags_are_checked_before_routing(self):
        for value in ("false", 1, None):
            source = FakeSource()
            with self.subTest(value=value), self.assertRaises(AudioError):
                LinuxRouter(source).toggle({**configuration(), "move_playback_streams": value})
            self.assertEqual(source.calls, [])

    def test_malformed_references_fail_before_the_tray_builds_device_choices(self):
        for value in (True, {"uid": "missing-name"}, {"name": "Device", "uid": ["not-a-name"]}):
            with self.subTest(value=value), self.assertRaisesRegex(AudioError, "speaker_device"):
                linux_config({"speaker_device": value})

    def test_missing_target_and_mid_switch_failure_never_move_streams(self):
        for missing in (True, False):
            source = FakeSource()
            source.move_streams = Mock()
            if missing:
                source.available["input"] = [MIC]
            else:
                source.fail_input = True
            with self.subTest(missing=missing), self.assertRaises(AudioError):
                LinuxRouter(source).toggle({**configuration(), "move_playback_streams": True})
            self.assertEqual(source.state["output"], DESKTOP)
            self.assertEqual(source.state["input"], MIC)
            source.move_streams.assert_not_called()

    def test_unconfirmed_default_is_rolled_back_without_moving_streams(self):
        source = FakeSource()
        source.ignore_output = True
        source.move_streams = Mock()
        with self.assertRaisesRegex(AudioError, "Previous routing restored"):
            LinuxRouter(source).toggle({**configuration(), "move_playback_streams": True})
        self.assertEqual(source.state["input"], MIC)
        source.move_streams.assert_not_called()

    def test_stream_sync_is_opt_in_and_failures_keep_verified_defaults(self):
        source = FakeSource()
        source.move_streams = Mock(return_value=["stream rejected"])
        router = LinuxRouter(source)
        router.toggle(configuration())
        source.move_streams.assert_not_called()
        profile, warnings = router.toggle({
            **configuration(), "move_playback_streams": True, "move_recording_streams": True,
        })
        self.assertEqual(profile.output, DESKTOP)
        self.assertEqual(source.move_streams.call_args_list[0].args, (DESKTOP, "output"))
        self.assertEqual(source.move_streams.call_args_list[1].args, (MIC, "input"))
        self.assertEqual(warnings, ["stream rejected", "stream rejected"])

    def test_each_toggle_reloads_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            router = LinuxRouter(FakeSource())
            write_config(configuration(None, None), path)
            with patch("audio_toggle_linux_core.routing_lock", return_value=contextlib.nullcontext()):
                toggle_from_file(router, path)
                write_config({**configuration(None, None), "speaker_device": "disconnected"}, path)
                with self.assertRaisesRegex(AudioError, "unavailable"):
                    toggle_from_file(router, path)


class PulseAdapterTests(unittest.TestCase):
    def setUp(self):
        self.source = PulseAudioSource("/fake/pactl")

    def test_json_monitor_filter_preserves_real_mics_and_uses_symbolic_ids(self):
        records = [
            {"index": 1, "name": "microphone", "description": "Friendly", "monitor_of_sink": None},
            {"index": 2, "name": "a.monitor", "description": "Monitor"},
            {"index": 3, "name": "capture", "monitor_of_sink": 0},
            {"index": 4, "name": "legacy", "monitor_of_sink": "n/a"},
        ]
        self.assertEqual(
            parse_pulse_devices(records, "input"),
            [Device("Friendly", "microphone", "1"), Device("legacy", "legacy", "4")],
        )
        self.assertEqual(len(parse_pulse_devices(records, "input", include_monitors=True)), 4)
        for record in (None, {}, {"index": -1, "name": "broken"}, {"index": True, "name": "broken"}):
            with self.subTest(record=record), self.assertRaises(AudioError):
                parse_pulse_devices([record], "output")

    def test_text_fallback_is_only_used_when_json_option_is_unsupported(self):
        output = "Sink #2\n\tName: symbolic-output\n\tDescription: My Speakers\n"
        with patch.object(self.source, "_run", side_effect=[
            AudioError("pactl failed: unrecognized option '--format=json'"), output, output,
        ]) as run:
            self.assertEqual(self.source.devices("output"), [Device("My Speakers", "symbolic-output", "2")])
            self.source.devices("output")
        self.assertEqual(run.call_args_list[-1].args, ("list", "sinks"))
        for failure in ("Connection refused", "pactl timed out"):
            source = PulseAudioSource("/fake/pactl")
            with patch.object(source, "_run", side_effect=AudioError(failure)) as run:
                with self.assertRaises(AudioError):
                    source.devices("output")
            self.assertEqual(run.call_count, 1)

    def test_malformed_json_is_not_silently_reinterpreted_as_empty_devices(self):
        for value in ("{", "{}", "[null]"):
            with patch.object(self.source, "_run", return_value=value):
                with self.subTest(value=value), self.assertRaises(AudioError):
                    self.source.devices("output")

    def test_old_pactl_default_command_falls_back_to_c_locale_info(self):
        with patch.object(self.source, "_run", side_effect=[
            AudioError("pactl failed: No valid command specified."), "Default Sink: headset\n",
        ]):
            with patch.object(self.source, "devices", return_value=[HEADSET]):
                self.assertEqual(self.source.current("output"), HEADSET)

    def test_text_sources_and_streams_preserve_monitor_and_route_fields(self):
        self.assertEqual(parse_pulse_text(
            'Source #4\n Name: loop\n Description: Loop\n Monitor of Sink: 0\n'
            'Source #5\n Name: mic\n Monitor of Sink: n/a\n'
        ), [
            {"index": "4", "name": "loop", "description": "Loop", "monitor_of_sink": "0"},
            {"index": "5", "name": "mic", "monitor_of_sink": "n/a"},
        ])
        self.assertEqual(parse_pulse_text("Sink Input #3\n Sink: 9\n"), [{"index": "3", "sink": "9"}])
        with self.assertRaises(AudioError):
            parse_pulse_text("an unexpected server response")

    def test_pactl_calls_have_deadlines_c_locale_and_literal_argument_boundaries(self):
        with patch("audio_toggle_linux_core.subprocess.run", return_value=SimpleNamespace(stdout="")) as run:
            self.source.set_device(Device("X", "-endpoint with spaces"), "output")
        self.assertEqual(run.call_args.args[0], [
            "/fake/pactl", "--", "set-default-sink", "-endpoint with spaces",
        ])
        self.assertEqual(run.call_args.kwargs["env"]["LC_ALL"], "C")
        self.assertEqual(run.call_args.kwargs["timeout"], 5)
        with patch("audio_toggle_linux_core.subprocess.run",
                   side_effect=subprocess.TimeoutExpired("pactl", 5)):
            with self.assertRaisesRegex(AudioError, "timed out"):
                self.source.current("output")

    def test_stream_move_is_read_back_and_disappearing_streams_are_not_failures(self):
        for after in ([{"index": 3, "sink": 2}], []):
            with self.subTest(after=after):
                with patch.object(self.source, "records", side_effect=[[{"index": 3, "sink": 1, "client": 2}], after]):
                    with patch.object(self.source, "_run") as run:
                        self.assertEqual(self.source.move_streams(HEADSET, "output"), [])
                self.assertEqual(run.call_args.args, ("--", "move-sink-input", "3", HEADSET.uid))
                self.assertIsNotNone(run.call_args.kwargs["deadline"])

    def test_rejected_and_ignored_stream_moves_produce_warnings(self):
        for failure in (None, AudioError("move rejected")):
            with self.subTest(failure=failure):
                with patch.object(self.source, "records", return_value=[{"index": 3, "source": 1, "client": 2}]):
                    with patch.object(self.source, "_run", side_effect=failure):
                        warnings = self.source.move_streams(HEADSET, "input")
                self.assertEqual(len(warnings), 1)
                self.assertIn("source-outputs #3", warnings[0])

    def test_stream_verification_timeout_does_not_repeat_for_every_stream(self):
        with patch.object(self.source, "records", side_effect=[
            [{"index": 3, "sink": 1, "client": 2}, {"index": 4, "sink": 1, "client": 2}], AudioError("deadline"),
        ]):
            with patch.object(self.source, "_run") as run:
                warnings = self.source.move_streams(HEADSET, "output")
        self.assertEqual(run.call_count, 1)
        self.assertIn("Could not verify", warnings[0])

    def test_server_owned_remap_streams_are_never_moved(self):
        with patch.object(self.source, "records", return_value=[
            {"index": 3, "source": 1, "client": None},
            {"index": 4, "source": 1, "client": "n/a"},
        ]):
            with patch.object(self.source, "_run") as run:
                self.assertEqual(self.source.move_streams(HEADSET, "input"), [])
        run.assert_not_called()


class LinuxConfigurationTests(unittest.TestCase):
    def test_numeric_microphones_beyond_letters_and_optional_input(self):
        devices = [Device(str(index), str(index)) for index in range(40)]
        self.assertEqual(choose_device(devices, "35", optional=True), devices[35].reference())
        self.assertIsNone(choose_device([], "", optional=True))
        with self.assertRaises(KeyboardInterrupt):
            choose_device(devices, "q", optional=True)

    def test_wizard_preserves_stream_flags_and_unrelated_settings(self):
        source = Mock()
        source.selectable_devices.side_effect = [[DESKTOP, HEADSET], []]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            write_config({"move_playback_streams": True, "custom": {"keep": 1}}, path)
            answers = iter(("0", "", "1", "-", "yes"))
            with contextlib.redirect_stdout(io.StringIO()):
                configure_interactive(source, path, lambda _: next(answers))
            config = read_config(path)
        self.assertEqual(config["speaker_device"], DESKTOP.reference())
        self.assertIsNone(config["headset_input"])
        self.assertTrue(config["move_playback_streams"])
        self.assertEqual(config["custom"], {"keep": 1})

    def test_wizard_eof_never_saves_partial_choices(self):
        source = Mock()
        source.selectable_devices.side_effect = [[DESKTOP, HEADSET], []]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(EOFError):
                configure_interactive(source, path, Mock(side_effect=["0", "", EOFError()]))
            self.assertFalse(path.exists())

    def test_headless_check_does_not_import_gtk(self):
        source = Mock()
        source.selectable_devices.return_value = []
        source._run.return_value = "Server Name: Test"
        with patch("audio_toggle_linux.PulseAudioSource", return_value=source):
            with patch("audio_toggle_linux.load_tray", side_effect=AssertionError("GTK requested")):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(main(["--check"]), 0)

    @unittest.skipUnless(sys.platform == "linux", "Linux flock")
    def test_instance_lock_does_not_truncate_live_owner_or_unlink_inode(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".lock"
            first, second = InstanceLock(path), InstanceLock(path)
            self.assertTrue(first.acquire())
            inode = path.stat().st_ino
            contents = path.read_text()
            self.assertFalse(second.acquire())
            self.assertEqual(path.read_text(), contents)
            first.release()
            self.assertEqual(path.stat().st_ino, inode)
            self.assertTrue(second.acquire())
            second.release()
            self.assertEqual(path.stat().st_ino, inode)

    @unittest.skipUnless(sys.platform == "linux", "Linux flock")
    def test_unexpected_lock_errors_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch("fcntl.flock", side_effect=OSError("I/O failure")):
                with self.assertRaisesRegex(OSError, "I/O failure"):
                    InstanceLock(Path(directory) / ".lock").acquire()

    @unittest.skipUnless(sys.platform == "linux", "Linux flock")
    def test_routing_transactions_from_different_config_directories_contend(self):
        held, release, attempted = threading.Event(), threading.Event(), threading.Event()
        errors, acquisitions = [], []
        original_acquire = InstanceLock.acquire

        def acquire(lock):
            owned = original_acquire(lock)
            if threading.current_thread().name == "second-config":
                acquisitions.append(owned)
                attempted.set()
            return owned

        def first_operation(config):
            held.set()
            if not release.wait(5):
                raise RuntimeError("The test did not release its first transaction")
            return config

        def run(router, path):
            try:
                toggle_from_file(router, path)
            except Exception as error:
                errors.append(error)

        first, second = Mock(), Mock()
        first.toggle.side_effect = first_operation
        with tempfile.TemporaryDirectory() as directory:
            first_path = Path(directory) / "first" / "config.json"
            second_path = Path(directory) / "second" / "config.json"
            write_config({"owner": "first"}, first_path)
            write_config({"owner": "second"}, second_path)
            threads = [
                threading.Thread(target=run, args=(first, first_path)),
                threading.Thread(target=run, args=(second, second_path), name="second-config"),
            ]
            with patch("pwd.getpwuid", return_value=SimpleNamespace(pw_dir=directory)):
                with patch.object(InstanceLock, "acquire", acquire):
                    threads[0].start()
                    try:
                        self.assertTrue(held.wait(2))
                        threads[1].start()
                        self.assertTrue(attempted.wait(2))
                        self.assertFalse(acquisitions[0], "Different configurations acquired different routing locks")
                        second.toggle.assert_not_called()
                    finally:
                        release.set()
                        for thread in threads:
                            if thread.ident is not None:
                                thread.join(5)
        self.assertEqual(errors, [])
        self.assertTrue(all(not thread.is_alive() for thread in threads))
        second.toggle.assert_called_once_with({"owner": "second"})

    def test_deferred_exit_retains_operation_result_without_notification(self):
        app = AudioToggle.__new__(AudioToggle)
        app.actions = []
        app.quitting = True
        app._log = Mock()
        app._quit = Mock()
        app._notice = Mock()
        app._complete(None, "routing failed; rollback failed", None)
        app._log.assert_called_once_with("routing failed; rollback failed")
        app._quit.assert_called_once()
        app._notice.assert_not_called()

    def test_tray_work_runs_off_thread_and_returns_through_idle_callback(self):
        app = AudioToggle.__new__(AudioToggle)
        app.busy = False
        app.quitting = False
        app.actions = []
        app.status = Mock()
        app.GLib = Mock()
        complete = threading.Event()
        app.GLib.idle_add.side_effect = lambda *_: complete.set()
        seen = []
        main_thread = threading.get_ident()
        app._start(lambda: seen.append(threading.get_ident()))
        self.assertTrue(complete.wait(2))
        self.assertNotEqual(seen, [main_thread])
        self.assertEqual(app.GLib.idle_add.call_count, 1)

    def test_lifecycle_parser_distinguishes_python_options_from_script_arguments(self):
        self.assertEqual(python_script(["python3", "-u", "-X", "dev", "script.py", "--toggle"]), "script.py")
        self.assertIsNone(python_script(["python3", "-c", "script.py"]))
        self.assertIsNone(python_script(["python3", "-m", "script.py"]))
        self.assertEqual(python_script(["python3", "--", "script.py"]), "script.py")

    def test_desktop_entries_quote_paths_and_escape_field_codes(self):
        entry = desktop_entry('/usr/bin/python3', '/home/a b/100%/"$`\\app.py')
        self.assertIn('Exec="/usr/bin/python3" "', entry)
        self.assertIn("100%%", entry)
        self.assertIn("\\" * 2 + '"', entry)
        self.assertIn("\\\\$", entry)
        with self.assertRaises(RuntimeError):
            desktop_entry("/usr/bin/python3", "/home/bad\nExec=wrong")


if __name__ == "__main__":
    unittest.main()
