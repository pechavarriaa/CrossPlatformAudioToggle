import json
import os
import plistlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_stop_instances import BASH


ROOT = Path(__file__).resolve().parents[1]


class InstallerTests(unittest.TestCase):
    def test_launch_agent_uses_venv_interpreter_and_escapes_paths(self):
        source = (ROOT / "install_mac.sh").read_text(encoding="utf-8")
        helper = source.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / "Audio & Zo\u00eb"
            home.mkdir()
            runtime = home / "runtime.json"
            plist = home / "agent.plist"
            install = home / "installation"
            python = str(install / ".venv" / "bin" / "python")
            executable = str(home / "SwitchAudioSource")
            arguments = ["-", str(runtime), executable, str(plist), str(install)]
            with patch.object(sys, "argv", arguments), patch.object(sys, "executable", python):
                with patch.object(Path, "home", return_value=home):
                    exec(compile(helper, "install_mac.sh:plist", "exec"), {})
            with plist.open("rb") as file:
                agent = plistlib.load(file)
            self.assertEqual(agent["ProgramArguments"], [
                python, "-u", str(install / "audio_toggle_mac.py"),
            ])
            self.assertEqual(agent["StandardErrorPath"], str(home / "Library/Logs/audio_toggle_error.log"))
            self.assertEqual(json.loads(runtime.read_text())["switch_audio_source"], executable)
            self.assertFalse(Path(str(plist) + ".tmp").exists())

    @unittest.skipIf(os.name == "nt" or not BASH, "Requires a POSIX virtual environment")
    def test_reinstall_repairs_a_removed_homebrew_interpreter_link(self):
        source = (ROOT / "install_mac.sh").read_text(encoding="utf-8")
        command = next(line for line in source.splitlines() if line.startswith('"$PYTHON" -m venv '))
        with tempfile.TemporaryDirectory() as directory:
            install = Path(directory) / "Audio Toggle"
            environment = install / ".venv"
            binary = environment / "bin" / "python"
            binary.parent.mkdir(parents=True)
            binary.symlink_to(install / "removed-Cellar" / "python3.13")
            result = subprocess.run(
                [BASH, "-c", command + " --without-pip"],
                env={**os.environ, "PYTHON": sys.executable, "INSTALL_DIR": str(install)},
                text=True, capture_output=True, timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            result = subprocess.run(
                [str(binary), "-c", "import sys; print(sys.prefix)"],
                text=True, capture_output=True, timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(Path(result.stdout.strip()).resolve(), environment.resolve())


@unittest.skipUnless(BASH, "Bash is not available")
class InstallerLifecycleTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="audio-toggle-lifecycle-")
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name) / "Home & Audio"
        self.install = self.home / ".local" / "share" / "audio_toggle"
        self.install.mkdir(parents=True)
        self.script = self.install / "audio_toggle_mac.py"
        self.script.write_text("original installation", encoding="utf-8")
        config = self.home / ".config" / "audio_toggle"
        config.mkdir(parents=True)
        self.lock = config / ".audio_toggle.lock"
        self.lock.write_text("1234", encoding="utf-8")
        (self.home / "alive").touch()
        self.tools = self.home / "tools"
        (self.tools / "bin").mkdir(parents=True)
        self.executable("brew", """#!/bin/bash
case "$1" in
    --prefix) printf '%s\\n' "$TEST_TOOLS" ;;
    shellenv|list) ;;
    *) exit 80 ;;
esac
""")
        self.executable("python3.13", """#!/bin/bash
printf 'venv\\n' >> "$TEST_HOME/events"
if [[ -f "$TEST_HOME/alive" ]]; then exit 92; fi
exit 91
""")
        self.executable("SwitchAudioSource", "#!/bin/bash\nexit 0\n")

    def executable(self, name, content):
        path = self.tools / "bin" / name
        path.write_text(content, encoding="utf-8")
        path.chmod(0o755)

    def run_lifecycle(self, mode="uninstall", form="relative", flags="", cwd=None, refuse=False,
                      executable="/test/venv/bin/python3.13"):
        environment = {
            **os.environ, "HOME": str(self.home), "TEST_HOME": str(self.home),
            "TEST_TOOLS": str(self.tools), "TEST_CWD": str(cwd or self.install),
            "TEST_HELPER": str(ROOT / "uninstall_mac.sh"),
            "TEST_INSTALLER": str(ROOT / "install_mac.sh"), "TEST_MODE": mode,
            "TEST_FORM": form, "TEST_FLAGS": flags, "TEST_REFUSE": "yes" if refuse else "no",
            "TEST_EXECUTABLE": executable,
        }
        (self.home / "events").unlink(missing_ok=True)
        command = """
OSTYPE=darwin
if command -v cygpath >/dev/null 2>&1; then
    TEST_HOME=$(cygpath -u "$TEST_HOME")
    TEST_TOOLS=$(cygpath -u "$TEST_TOOLS")
    TEST_CWD=$(cygpath -u "$TEST_CWD")
    TEST_HELPER=$(cygpath -u "$TEST_HELPER")
    TEST_INSTALLER=$(cygpath -u "$TEST_INSTALLER")
fi
HOME="$TEST_HOME"
PATH="$TEST_TOOLS/bin:$PATH"
source "$TEST_HELPER"
case "$TEST_FORM" in
    relative) script=audio_toggle_mac.py ;;
    dotted) script=./audio_toggle_mac.py ;;
    absolute) script="$INSTALL_DIR/audio_toggle_mac.py" ;;
esac
TEST_COMMAND="/test/venv/bin/python3.13 $TEST_FLAGS $script"
launchctl() {
    if [[ "$1" == print ]]; then return 1; fi
    printf 'bootout\\n' >> "$TEST_HOME/events"
}
ps() {
    [[ -f "$TEST_HOME/alive" ]] || return 1
    case "$*" in
        "-p 1234 -o args=") printf '%s\\n' "$TEST_COMMAND" ;;
        "-p 1234 -o comm=") printf '%s\\n' "$TEST_EXECUTABLE" ;;
        *) return 2 ;;
    esac
}
lsof() { printf 'p1234\\nn%s\\n' "$TEST_CWD"; }
kill() {
    [[ "$*" == 1234 ]] || exit 90
    printf 'signal\\n' >> "$TEST_HOME/events"
    if [[ "$TEST_REFUSE" != yes ]]; then command rm "$TEST_HOME/alive"; fi
}
sleep() { :; }
read() { REPLY=n; }
sysctl() { printf '0\\n'; }
curl() { return 1; }
cp() {
    if [[ "$1" != */uninstall_mac.sh ]]; then
        [[ ! -f "$TEST_HOME/alive" ]] || return 92
        printf 'copy\\n' >> "$TEST_HOME/events"
    fi
    command cp "$@"
}
if [[ "$TEST_MODE" == install ]]; then
    source "$TEST_INSTALLER"
else
    uninstall_audio_toggle
fi
"""
        result = subprocess.run(
            [BASH, "-c", command], env=environment, input="n", text=True,
            capture_output=True, timeout=20,
        )
        events = (self.home / "events").read_text().splitlines()
        return result, events

    def test_uninstaller_stops_relative_and_absolute_script_arguments_before_removing_files(self):
        for form, flags in (("relative", ""), ("dotted", "-u"), ("absolute", "-X dev -u")):
            with self.subTest(form=form):
                self.install.mkdir(parents=True, exist_ok=True)
                self.script.write_text("original installation", encoding="utf-8")
                (self.home / "alive").touch()
                result, events = self.run_lifecycle(form=form, flags=flags)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("signal", events)
                self.assertFalse(self.install.exists())
                self.assertTrue(self.lock.exists())

    def test_uninstaller_preserves_files_when_the_process_does_not_stop(self):
        result, events = self.run_lifecycle(refuse=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("still running", result.stderr)
        self.assertEqual(events.count("signal"), 1)
        self.assertEqual(self.script.read_text(), "original installation")
        self.assertTrue(self.lock.exists())

    def test_another_working_directory_is_not_mistaken_for_the_installation(self):
        other = self.home / "other checkout"
        other.mkdir()
        result, events = self.run_lifecycle(cwd=other)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("signal", events)
        self.assertEqual(self.script.read_text(), "original installation")
        self.assertTrue(self.lock.exists())

    def test_python_command_strings_are_not_mistaken_for_an_installed_script(self):
        result, events = self.run_lifecycle(form="absolute", flags="-c")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("signal", events)
        self.assertEqual(self.script.read_text(), "original installation")

    def test_a_reused_non_python_pid_is_never_signalled(self):
        result, events = self.run_lifecycle(form="absolute", executable="/bin/bash")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("signal", events)
        self.assertEqual(self.script.read_text(), "original installation")

    def test_reinstall_stops_manual_instances_before_copying_code_or_rebuilding_the_venv(self):
        result, events = self.run_lifecycle(mode="install", form="dotted", flags="-u")
        self.assertEqual(result.returncode, 91, result.stdout + result.stderr)
        self.assertLess(events.index("signal"), events.index("copy"))
        self.assertLess(events.index("signal"), events.index("venv"))
        self.assertTrue(self.lock.exists())

    @unittest.skipIf(os.name == "nt", "Requires POSIX symlink creation")
    def test_reinstall_does_not_clear_a_symlinked_external_environment(self):
        external = self.home / "external"
        external.mkdir()
        marker = external / "keep"
        marker.touch()
        (self.install / ".venv").symlink_to(external, target_is_directory=True)
        result, events = self.run_lifecycle(mode="install")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("symlinked virtual environment", result.stderr)
        self.assertNotIn("venv", events)
        self.assertTrue(marker.exists())


if __name__ == "__main__":
    unittest.main()
