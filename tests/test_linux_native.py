"""Opt-in native integration using only an owned, private PulseAudio server."""

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from audio_toggle_core import read_config, write_config
from audio_toggle_linux_core import InstanceLock, LinuxRouter, PulseAudioSource, routing_lock
from audio_toggle_linux_lifecycle import process_identity, stop_installation


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(
    sys.platform == "linux" and os.environ.get("AUDIO_TOGGLE_NATIVE_TESTS") == "1",
    "Set AUDIO_TOGGLE_NATIVE_TESTS=1 on Linux with PulseAudio utilities installed.",
)
class PrivatePulseAudioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(prefix="audio-toggle-native-")
        cls.directory = Path(cls.temporary.name)
        cls.runtime = cls.directory / "runtime"
        cls.runtime.mkdir(mode=0o700)
        cls.environment = {
            **os.environ, "HOME": str(cls.directory),
            "XDG_RUNTIME_DIR": str(cls.runtime),
            "PULSE_RUNTIME_PATH": str(cls.runtime),
            "PULSE_STATE_PATH": str(cls.directory / "state"),
            "PULSE_SERVER": f"unix:{cls.runtime / 'pulse.sock'}",
            "LC_ALL": "C",
        }
        cls.log = (cls.directory / "pulse.log").open("w+")
        cls.server = subprocess.Popen([
            shutil.which("pulseaudio") or "pulseaudio",
            "-n", "--daemonize=no", "--use-pid-file=no", "--exit-idle-time=-1",
            "--disable-shm=yes", "--log-target=stderr",
            f"--load=module-native-protocol-unix socket={cls.runtime / 'pulse.sock'} auth-anonymous=1",
            "--load=module-null-sink sink_name=toggle_desktop",
            "--load=module-null-sink sink_name=toggle_headset",
        ], env=cls.environment, stdout=cls.log, stderr=cls.log)
        cls.addClassCleanup(cls.cleanup_server)
        cls.source = PulseAudioSource(environment=cls.environment, timeout=2)
        deadline = time.monotonic() + 10
        while True:
            try:
                cls.source._run("info")
                break
            except Exception:
                if cls.server.poll() is not None or time.monotonic() > deadline:
                    cls.log.seek(0)
                    raise RuntimeError(f"Private PulseAudio did not start:\n{cls.log.read()}")
                time.sleep(0.1)
        for name, sink in (("toggle_desktop_mic", "toggle_desktop"), ("toggle_headset_mic", "toggle_headset")):
            cls.source._run(
                "load-module", "module-remap-source", f"master={sink}.monitor", f"source_name={name}",
            )

    @classmethod
    def cleanup_server(cls):
        if cls.server.poll() is None:
            cls.server.terminate()
            try:
                cls.server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                cls.server.kill()
                cls.server.wait(timeout=5)
        cls.log.close()
        cls.temporary.cleanup()

    def setUp(self):
        self.source = self.__class__.source
        self.outputs = {device.uid: device for device in self.source.selectable_devices("output")}
        self.inputs = {device.uid: device for device in self.source.selectable_devices("input")}
        self.assertIn("toggle_desktop_mic", self.inputs)
        self.assertNotIn("toggle_desktop.monitor", self.inputs)
        self.source.set_device(self.outputs["toggle_desktop"], "output")
        self.source.set_device(self.inputs["toggle_desktop_mic"], "input")

    def configuration(self, microphone=True):
        return {
            "speaker_device": self.outputs["toggle_desktop"].reference(),
            "headset_output": self.outputs["toggle_headset"].reference(),
            "speaker_input": self.inputs["toggle_desktop_mic"].reference() if microphone else None,
            "headset_input": self.inputs["toggle_headset_mic"].reference() if microphone else None,
        }

    def wait_for(self, condition, message):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if condition():
                return
            time.sleep(0.05)
        self.fail(message)

    def owned_process(self, arguments, **options):
        process = subprocess.Popen(arguments, env=self.environment, **options)

        def cleanup():
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
            for stream in (process.stdin, process.stdout, process.stderr):
                if stream:
                    stream.close()
        self.addCleanup(cleanup)
        return process

    def test_native_defaults_optional_microphone_and_legacy_uids(self):
        router = LinuxRouter(self.source)
        profile, warnings = router.toggle(self.configuration())
        self.assertEqual(profile.output.uid, "toggle_headset")
        self.assertEqual(self.source.current("input").uid, "toggle_headset_mic")
        self.assertEqual(warnings, [])
        router.toggle(self.configuration())
        self.assertEqual(self.source.current("output").uid, "toggle_desktop")
        profile, _ = router.toggle({
            "speaker_device": "toggle_desktop", "headset_output": "toggle_headset",
        })
        self.assertEqual(profile.output.uid, "toggle_headset")
        self.assertEqual(self.source.current("input").uid, "toggle_desktop_mic")

    def test_real_playback_and_recording_streams_move_only_after_opt_in(self):
        playback = self.owned_process(
            ["pacat", "--playback", "--raw", "--device=toggle_desktop"],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        recording = self.owned_process(
            ["parec", "--raw", "--device=toggle_desktop_mic"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        self.wait_for(lambda: len(self.source.records("sink-inputs")) == 1, "Playback stream did not start")
        # Remap sources also create source-outputs; identify only this test's recording client.
        def recording_streams():
            return [
                item for item in self.source.records("source-outputs")
                if item.get("properties", {}).get("application.process.id") == str(recording.pid)
            ]
        self.wait_for(recording_streams, "Recording stream did not start")
        self.assertIsNone(playback.poll())
        router = LinuxRouter(self.source)
        _, warnings = router.toggle(self.configuration())
        self.assertEqual(warnings, [])
        # Some server versions automatically move streams on default changes.
        # Hold defaults constant so this proves the explicit moves, not server policy.
        shared = {
            **self.configuration(), "speaker_device": self.outputs["toggle_headset"].reference(),
            "speaker_input": None,
        }
        router.toggle(shared)
        playback_index = str(self.source.records("sink-inputs")[0]["index"])
        recording_index = str(recording_streams()[0]["index"])
        self.source._run("move-sink-input", playback_index, "toggle_desktop")
        self.source._run("move-source-output", recording_index, "toggle_desktop_mic")
        _, warnings = router.toggle({
            **shared, "move_playback_streams": True, "move_recording_streams": True,
        })
        self.assertEqual(warnings, [])
        self.assertEqual(str(self.source.records("sink-inputs")[0]["sink"]), self.outputs["toggle_headset"].device_id)
        self.assertEqual(str(recording_streams()[0]["source"]), self.inputs["toggle_headset_mic"].device_id)

    @unittest.skipUnless(os.environ.get("AUDIO_TOGGLE_NATIVE_GTK") == "1", "Needs GTK indicators and an X display")
    def test_installer_desktop_entry_tray_upgrade_and_targeted_shutdown(self):
        home = self.directory / 'home with spaces 100% "$`'
        home.mkdir()
        environment = {
            **self.environment, "HOME": str(home), "AUDIO_TOGGLE_PYTHON": sys.executable,
        }
        command = ["bash", str(ROOT / "install_linux.sh")]
        subprocess.run(command, env=environment, cwd="/", check=True, capture_output=True, timeout=30)
        installed = home / ".local" / "share" / "audio_toggle" / "audio_toggle_linux.py"
        desktop = home / ".local" / "share" / "applications" / "audio-toggle.desktop"
        subprocess.run(["desktop-file-validate", str(desktop)], check=True, capture_output=True, timeout=5)
        from gi.repository import Gio, GLib
        launch = Gio.DesktopAppInfo.new_from_filename(str(desktop))
        self.assertIsNotNone(launch)
        _, arguments = GLib.shell_parse_argv(launch.get_commandline())
        self.assertEqual(arguments[0], sys.executable)
        self.assertEqual(arguments[1].replace("%%", "%"), str(installed))
        self.assertIn("100%%", launch.get_commandline())
        config_path = home / ".config" / "audio_toggle" / "config.json"
        write_config({**self.configuration(), "custom": {"preserved": True}}, config_path)
        lock_path = config_path.parent / ".audio_toggle.lock"
        context = Gio.AppLaunchContext()
        for key, value in environment.items():
            context.setenv(key, value)
        self.addCleanup(lambda: stop_installation(installed))
        self.assertTrue(launch.launch([], context))
        self.wait_for(
            lambda: lock_path.exists() and lock_path.read_text().isdecimal()
            and process_identity(Path("/proc") / lock_path.read_text(), installed) is not None,
            "The generated desktop entry did not launch the correct script",
        )
        stop_installation(installed)
        logfile = (home / "tray-test.log").open("w+")
        self.addCleanup(logfile.close)
        process = subprocess.Popen(
            [sys.executable, "-u", str(installed)], env=environment, stdout=logfile, stderr=logfile,
        )
        self.addCleanup(lambda: self.stop_owned_tray(process))
        self.wait_for(lambda: lock_path.exists() and lock_path.read_text() == str(process.pid), "Tray did not acquire its lock")
        self.wait_for(
            lambda: "Audio Toggle tray ready." in (home / "tray-test.log").read_text(),
            "Tray did not finish loading GTK and register its shutdown handlers",
        )
        if process.poll() is not None:
            logfile.seek(0)
            self.fail(f"Tray exited at startup: {logfile.read()}")
        # Reinstall must stop the exact prior tray and preserve configuration.
        subprocess.run(command, env=environment, cwd="/", check=True, capture_output=True, timeout=30)
        process.wait(timeout=5)
        self.assertEqual(process.returncode, 0)
        self.assertEqual(read_config(config_path)["custom"], {"preserved": True})
        subprocess.run(
            [sys.executable, str(installed), "--check"], env=environment,
            check=True, capture_output=True, timeout=10,
        )
        inode = lock_path.stat().st_ino
        subprocess.run(
            ["bash", str(installed.parent / "uninstall_linux.sh")], env=environment,
            stdin=subprocess.DEVNULL, check=True, capture_output=True, timeout=30,
        )
        self.assertFalse(installed.exists())
        self.assertTrue(config_path.exists())
        self.assertEqual(lock_path.stat().st_ino, inode)

    def stop_owned_tray(self, process):
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)

    def test_shutdown_resolves_relative_scripts_but_does_not_match_script_arguments(self):
        directory = self.directory / "shutdown-test"
        directory.mkdir()
        script = directory / "audio_toggle_linux.py"
        script.write_text("import time\ntime.sleep(30)\n")
        process = subprocess.Popen([sys.executable, "-u", "-W", "ignore", script.name], cwd=directory)
        other = self.owned_process([
            sys.executable, "-c", "import time; time.sleep(30)", str(script),
        ])
        self.addCleanup(lambda: self.stop_owned_tray(process))
        time.sleep(0.1)
        stop_installation(script)
        process.wait(timeout=5)
        self.assertIsNotNone(process.poll())
        self.assertIsNone(other.poll())

    def test_cli_with_a_custom_config_waits_for_the_shared_routing_lock(self):
        directory = self.directory / "another-config-directory"
        directory.mkdir()
        config = directory / "config.json"
        write_config(self.configuration(), config)
        arguments = [sys.executable, str(ROOT / "audio_toggle_linux.py"), "--toggle", "--config", str(config)]
        with routing_lock():
            result = subprocess.run(
                arguments, env=self.environment, text=True, capture_output=True, timeout=15,
            )
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn("Another audio operation", result.stderr)
            self.assertEqual(self.source.current("output").uid, "toggle_desktop")
        result = subprocess.run(
            arguments, env=self.environment, text=True, capture_output=True, timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.source.current("output").uid, "toggle_headset")

    def test_stop_helper_retains_the_live_lock_inode_and_waits_for_shutdown(self):
        home = self.directory / "stop-helper-home"
        installed = home / ".local" / "share" / "audio_toggle" / "audio_toggle_linux.py"
        installed.parent.mkdir(parents=True)
        lock_path = home / ".config" / "audio_toggle" / ".audio_toggle.lock"
        signaled, release = home / "signaled", home / "release"
        installed.write_text(
            "import signal, sys, time\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "from audio_toggle_linux_core import InstanceLock\n"
            "from pathlib import Path\n"
            "AUDIO_TOGGLE_ID = 'AudioToggle-pechavarriaa-CrossPlatformAudioToggle-v1.0'\n"
            f"lock = InstanceLock({str(lock_path)!r})\n"
            "assert lock.acquire()\n"
            "def quit(*args):\n"
            f"    Path({str(signaled)!r}).touch()\n"
            "    deadline = time.monotonic() + 8\n"
            f"    while not Path({str(release)!r}).exists() and time.monotonic() < deadline:\n"
            "        time.sleep(0.02)\n"
            "    lock.release()\n"
            "    sys.exit(0)\n"
            "signal.signal(signal.SIGTERM, quit)\n"
            "print('ready', flush=True)\n"
            "while True: time.sleep(0.1)\n"
        )
        process = self.owned_process(
            [sys.executable, str(installed)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        self.assertEqual(process.stdout.readline().strip(), b"ready")
        inode = lock_path.stat().st_ino
        helper = subprocess.Popen(
            ["bash", str(ROOT / "stop_all_instances.sh")],
            env={**self.environment, "HOME": str(home), "AUDIO_TOGGLE_PYTHON": sys.executable},
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        self.addCleanup(lambda: self.stop_owned_tray(helper))
        self.addCleanup(release.touch)
        helper.stdin.write("y\n")
        helper.stdin.flush()
        try:
            self.wait_for(signaled.exists, "The stop helper did not signal the verified installed process")
            self.assertIsNone(helper.poll(), "The helper returned before the process finished")
            self.assertEqual(lock_path.stat().st_ino, inode)
            contender = InstanceLock(lock_path)
            self.addCleanup(contender.release)
            self.assertFalse(contender.acquire())
        finally:
            release.touch()
        stdout, stderr = helper.communicate(timeout=15)
        self.assertEqual(helper.returncode, 0, stdout + stderr)
        process.wait(timeout=5)
        self.assertEqual(process.returncode, 0)
        self.assertEqual(lock_path.stat().st_ino, inode)
        self.assertTrue(contender.acquire())
        contender.release()


if __name__ == "__main__":
    unittest.main()
