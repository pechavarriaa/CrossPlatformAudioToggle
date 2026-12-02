import contextlib
import importlib.util
import io
import json
import shlex
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import audio_toggle_core as core
from audio_toggle_core import Device
from audio_toggle_apps import AppSyncResult, AudioError


ROOT = Path(__file__).resolve().parents[1]


def load_ui():
    class MenuItem:
        def __init__(self, title, callback=None):
            self.title = title
            self.callback = callback

    modules = {
        "rumps": types.SimpleNamespace(App=object, MenuItem=MenuItem),
        "fcntl": types.SimpleNamespace(flock=Mock(), LOCK_EX=2, LOCK_NB=4, LOCK_UN=8),
        "AppKit": types.SimpleNamespace(
            NSApplication=Mock(), NSApplicationActivationPolicyAccessory=1,
        ),
        "Foundation": types.SimpleNamespace(NSBundle=Mock()),
        "PyObjCTools": types.ModuleType("PyObjCTools"),
        "PyObjCTools.AppHelper": types.SimpleNamespace(callAfter=Mock()),
        "UserNotifications": None,
    }
    spec = importlib.util.spec_from_file_location("audio_toggle_mac_test_ui", ROOT / "audio_toggle_mac.py")
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, modules):
        spec.loader.exec_module(module)
    return module


ui = load_ui()


class MenuBarTests(unittest.TestCase):
    def make_app(self):
        app = ui.AudioToggle.__new__(ui.AudioToggle)
        app._worker_active = False
        app._quit_requested = False
        app._toggle_item = ui.rumps.MenuItem("Toggle Audio")
        app._status_item = ui.rumps.MenuItem("Ready")
        app.show_notification = Mock()
        return app

    def test_slow_operation_returns_without_blocking_and_updates_on_main_thread(self):
        app = self.make_app()
        started, release, completed = threading.Event(), threading.Event(), threading.Event()
        scheduled = []

        def operation():
            started.set()
            release.wait(5)
            return "Audio Toggle", "Switched"

        def schedule(callback, *arguments):
            scheduled.append((callback, arguments))
            completed.set()

        with patch.object(ui, "callAfter", side_effect=schedule):
            try:
                app._start_operation(operation)
                self.assertTrue(started.wait(3))
                self.assertTrue(app._worker_active)
                app.show_notification.assert_not_called()
                app._start_operation(Mock(side_effect=AssertionError("Duplicate operation")))
            finally:
                release.set()
                self.assertTrue(completed.wait(3))
        callback, arguments = scheduled[0]
        callback(*arguments)
        self.assertFalse(app._worker_active)
        app.show_notification.assert_called_once_with("Audio Toggle", "Switched")
        self.assertEqual(len(scheduled), 1)

    def test_quit_waits_for_inflight_routing_to_finish(self):
        app = self.make_app()
        app._worker_active = True
        log = io.StringIO()
        with contextlib.redirect_stdout(log):
            with patch.object(ui.rumps, "quit_application", create=True) as quit_app:
                quit_app.side_effect = lambda: self.assertIn("Audio Toggle: Switched", log.getvalue())
                app.quit_app(None)
                quit_app.assert_not_called()
                self.assertTrue(app._quit_requested)
                app._finish_operation(("Audio Toggle", "Switched"), None)
                quit_app.assert_called_once_with()
        app.show_notification.assert_not_called()

    def test_quit_logs_switch_and_rollback_failures_before_exiting_without_notifying(self):
        app = self.make_app()
        app._quit_requested = True
        error = AudioError("Switch failed. Rollback failed; routing needs attention.")
        log = io.StringIO()
        with contextlib.redirect_stdout(log):
            with patch.object(ui.rumps, "quit_application", create=True) as quit_app:
                quit_app.side_effect = lambda: self.assertIn(str(error), log.getvalue())
                app._finish_operation(None, error)
                quit_app.assert_called_once_with()
        app.show_notification.assert_not_called()

    def test_configuration_reuses_the_interpreter_and_quotes_unicode_shell_paths(self):
        app = self.make_app()
        executable = str(ROOT / "Zo\u00eb's Audio" / ".venv" / "bin" / "python")
        script = str(ROOT / "Zo\u00eb's Audio" / "audio_toggle_mac.py")
        app._start_operation = lambda operation: operation()
        with patch.object(ui.sys, "executable", executable), patch.object(ui, "__file__", script):
            with patch.object(ui.subprocess, "run") as run:
                app.configure_devices(None)
        arguments = run.call_args.args[0]
        applescript = arguments[2]
        line = next(line for line in applescript.splitlines() if line.startswith("do script "))
        command = json.loads(line[len("do script "):])
        self.assertEqual(shlex.split(command), [executable, str(Path(script).resolve()), "--configure"])
        self.assertNotIn("\\u00", applescript)
        self.assertNotIn("repeat", applescript)
        self.assertEqual(run.call_args.kwargs["timeout"], 30)

    def test_notification_denial_is_visible_in_the_menu(self):
        app = self.make_app()
        app._notification_item = ui.rumps.MenuItem("")
        app._notification_permission(False, None)
        self.assertIn("disabled", app._notification_item.title)
        self.assertFalse(app._notifications_allowed)

    def test_invalid_app_configuration_is_rejected_before_switching_system_audio(self):
        app = self.make_app()
        app.router = Mock()
        app._start_operation = lambda operation: operation()
        with patch.object(ui, "read_config", return_value={"managed_apps": {"unknown": {"enabled": True}}}):
            with self.assertRaises(AudioError):
                app.toggle_audio(None)
        app.router.toggle.assert_not_called()

    def test_failed_system_switch_never_changes_managed_app_settings(self):
        app = self.make_app()
        app.router = Mock()
        app.router.toggle.side_effect = AudioError("System switch failed.")
        app._start_operation = lambda operation: operation()
        with patch.object(ui, "read_config", return_value={"managed_apps": {"teams": {"enabled": True}}}):
            with patch.object(ui, "sync_managed_apps") as synchronize:
                with self.assertRaises(AudioError):
                    app.toggle_audio(None)
        synchronize.assert_not_called()

    def test_app_failure_is_reported_as_partial_success_not_a_system_rollback(self):
        app = self.make_app()
        app.router = Mock()
        app.router.toggle.return_value = ui.Profile("Headset", Device("Headphones", "u", "1"), None)
        result = []
        app._start_operation = lambda operation: result.append(operation())
        with patch.object(ui, "read_config", return_value={"managed_apps": {"teams": {"enabled": True}}}):
            with patch.object(ui, "sync_managed_apps", return_value=[
                AppSyncResult("Microsoft Teams", "failed", "Accessibility permission needed."),
            ]):
                app.toggle_audio(None)
        self.assertIn("System audio switched; app setup needs attention.", result[0][1].splitlines()[0])
        self.assertIn("Accessibility permission needed", result[0][1])
        app.router.toggle.assert_called_once()

    def test_manual_app_sync_reads_defaults_without_switching_system_routes(self):
        app = self.make_app()
        app._start_operation = lambda operation: operation()
        output, microphone = Device("Headphones", "out", "1"), Device("Mic", "in", "2")
        source = Mock()
        source.current.side_effect = [output, microphone]
        source.devices.return_value = [microphone]
        with patch.object(ui, "read_config", return_value={"managed_apps": {"teams": {"enabled": True}}}):
            with patch.object(ui, "AudioSource", return_value=source):
                with patch.object(ui, "sync_managed_apps", return_value=[]) as synchronize:
                    app.sync_apps(None)
        profile = synchronize.call_args.args[0]
        self.assertEqual((profile.output, profile.input), (output, microphone))
        source.set_device.assert_not_called()

    def test_contending_instance_does_not_truncate_pid_or_remove_lock_inode(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "audio.lock"
            first, second = self.make_app(), self.make_app()
            first.lockfile_path = second.lockfile_path = path
            first.lockfile = second.lockfile = None
            with patch.object(ui.fcntl, "flock", side_effect=[None, BlockingIOError(), None]):
                with patch.object(ui.atexit, "register"):
                    self.assertTrue(first._acquire_lock())
                    original_pid = path.read_text()
                    self.assertFalse(second._acquire_lock())
                    self.assertEqual(path.read_text(), original_pid)
                    first._release_lock()
                    first._release_lock()
            self.assertTrue(path.exists())


class ConfigurationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "config.json"
        core.write_config({}, self.path)
        patches = (
            patch.object(ui, "read_config", side_effect=lambda: core.read_config(self.path)),
            patch.object(ui, "update_config", side_effect=(
                lambda changes, **kwargs: core.update_config(changes, self.path, **kwargs)
            )),
        )
        self.read_config, self.update_config = [item.start() for item in patches]
        for item in patches:
            self.addCleanup(item.stop)

    def test_wizard_can_save_profiles_on_a_machine_without_microphones(self):
        desktop, headset = Device("Speakers", "desktop", "1"), Device("Headphones", "headset", "2")
        source = Mock()
        source.devices.side_effect = lambda kind: [desktop, headset] if kind == "output" else []
        selections = io.StringIO("0\n\n1\n\nn\n\n")
        with patch.object(ui, "AudioSource", return_value=source):
            with patch.object(ui, "open", return_value=selections, create=True):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(ui.configure_interactive(), 0)
        config = core.read_config(self.path)
        self.assertEqual(config["speaker_device"], desktop.reference())
        self.assertEqual(config["headset_output"], headset.reference())
        self.assertIsNone(config["speaker_input"])
        self.assertIsNone(config["headset_input"])
        self.assertFalse(config["switch_system_audio"])
        self.assertTrue(selections.closed)

    def test_all_microphones_remain_selectable_beyond_letter_labels(self):
        devices = [Device(f"Mic {index}", f"uid-{index}", str(index + 1)) for index in range(30)]
        with contextlib.redirect_stdout(io.StringIO()):
            selected = ui._select_device(devices, io.StringIO("29\n"), "Input: ", optional=True)
        self.assertEqual(selected, devices[29])

    def test_configuration_eof_cancels_without_overwriting_existing_config(self):
        source = Mock()
        source.devices.side_effect = [[Device("Speakers", "desktop", "1")], []]
        with patch.object(ui, "AudioSource", return_value=source):
            with patch.object(ui, "open", return_value=io.StringIO(""), create=True):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(ui.configure_interactive(), 0)
        self.update_config.assert_not_called()

    def test_reconfiguring_devices_preserves_managed_app_preferences(self):
        settings = {"teams": {"enabled": True, "labels": {"speaker": "Altavoz"}}}
        core.write_config({"managed_apps": settings}, self.path)
        source = Mock()
        source.devices.side_effect = [
            [Device("Speakers", "out-a", "1"), Device("Headphones", "out-b", "2")], [],
        ]
        with patch.object(ui, "AudioSource", return_value=source):
            with patch.object(ui, "open", return_value=io.StringIO("0\n\n1\n\nn\n\n"), create=True):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(ui.configure_interactive(), 0)
        self.assertEqual(core.read_config(self.path)["managed_apps"], settings)

    def test_overlapping_device_wizard_does_not_reenable_teams_disabled_during_input(self):
        core.write_config({"managed_apps": {"teams": {"enabled": True}}}, self.path)
        source = Mock()
        source.devices.side_effect = [
            [Device("Speakers", "out-a", "1"), Device("Headphones", "out-b", "2")], [],
        ]

        class ConcurrentInput(io.StringIO):
            def readline(tty):
                core.update_config({"managed_apps": {"teams": {"enabled": False}}}, self.path)
                return super().readline()

        with patch.object(ui, "AudioSource", return_value=source):
            with patch.object(ui, "open", return_value=ConcurrentInput("0\n\n1\n\nn\n\n"), create=True):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(ui.configure_interactive(), 0)
        saved = core.read_config(self.path)
        self.assertFalse(saved["managed_apps"]["teams"]["enabled"])
        self.assertEqual(saved["headset_output"]["uid"], "out-b")

    def test_app_management_requires_explicit_opt_in_and_preserves_device_profiles(self):
        for answer, expected in (("\n", False), ("y\n", True)):
            core.write_config({"speaker_device": {"name": "Speakers", "uid": "desktop"}}, self.path)
            with self.subTest(answer=answer):
                with patch.object(ui, "open", return_value=io.StringIO(answer), create=True):
                    with contextlib.redirect_stdout(io.StringIO()):
                        self.assertEqual(ui.configure_apps_interactive(), 0)
                config = core.read_config(self.path)
                self.assertEqual(config["managed_apps"]["teams"]["enabled"], expected)
                self.assertEqual(config["speaker_device"]["uid"], "desktop")

    def test_disabling_an_app_preserves_its_aliases_and_labels(self):
        options = {"enabled": True, "device_names": {"uid": "Teams label"}, "labels": {"speaker": "Altavoz"}}
        core.write_config({"managed_apps": {"teams": options}}, self.path)
        with patch.object(ui, "open", return_value=io.StringIO("n\n"), create=True):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(ui.configure_apps_interactive(), 0)
        saved = core.read_config(self.path)["managed_apps"]["teams"]
        self.assertFalse(saved["enabled"])
        self.assertEqual(saved["device_names"], options["device_names"])
        self.assertEqual(saved["labels"], options["labels"])

    def test_overlapping_app_wizard_preserves_fresh_profiles_and_app_aliases(self):
        core.write_config({
            "speaker_device": {"name": "Old speakers", "uid": "old"},
            "managed_apps": {"teams": {"enabled": True, "device_names": {"uid": "Old alias"}}},
        }, self.path)

        class ConcurrentInput(io.StringIO):
            def readline(tty):
                core.update_config({
                    "speaker_device": {"name": "New speakers", "uid": "new"},
                    "managed_apps": {"teams": {"device_names": {"uid": "New alias"}}},
                }, self.path)
                return super().readline()

        with patch.object(ui, "open", return_value=ConcurrentInput("n\n"), create=True):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(ui.configure_apps_interactive(), 0)
        saved = core.read_config(self.path)
        self.assertEqual(saved["speaker_device"]["uid"], "new")
        self.assertEqual(saved["managed_apps"]["teams"]["device_names"]["uid"], "New alias")
        self.assertFalse(saved["managed_apps"]["teams"]["enabled"])

    def test_cancelling_app_configuration_does_not_save_or_enable_automation(self):
        with patch.object(ui, "open", return_value=io.StringIO("q\n"), create=True):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(ui.configure_apps_interactive(), 0)
        self.update_config.assert_not_called()


if __name__ == "__main__":
    unittest.main()
