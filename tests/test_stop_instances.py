import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BASH = shutil.which("bash")
if os.name == "nt":
    git = shutil.which("git")
    BASH = str(Path(git).parent.parent / "bin" / "bash.exe") if git else None
    if BASH and not Path(BASH).is_file():
        BASH = None


@unittest.skipUnless(BASH, "Bash is not available")
class StopInstancesTests(unittest.TestCase):
    def run_helper(self, options="-u", verified=True, running=True, answer="y"):
        with tempfile.TemporaryDirectory(prefix="audio-toggle-stop-") as directory:
            home = Path(directory)
            lock = home / ".config" / "audio_toggle" / ".audio_toggle.lock"
            lock.parent.mkdir(parents=True)
            lock.write_text("1234", encoding="utf-8")
            script = home / "Audio Toggle install" / "audio_toggle_mac.py"
            script.parent.mkdir()
            script.write_text(
                "AudioToggle-pechavarriaa-CrossPlatformAudioToggle-v1.0" if verified else "another app",
                encoding="utf-8",
            )
            killed = home / "killed"
            environment = {
                **os.environ,
                "TEST_HOME": str(home), "TEST_SCRIPT": str(script),
                "TEST_HELPER": str(ROOT / "stop_all_instances.sh"),
                "TEST_OPTIONS": options, "TEST_RUNNING": "yes" if running else "no",
            }
            command = """
OSTYPE=darwin
if command -v cygpath >/dev/null 2>&1; then
    TEST_HOME=$(cygpath -u "$TEST_HOME")
    TEST_SCRIPT=$(cygpath -u "$TEST_SCRIPT")
    TEST_HELPER=$(cygpath -u "$TEST_HELPER")
fi
HOME="$TEST_HOME"
ps() {
    if [[ "$TEST_RUNNING" == yes ]]; then
        printf '   1234 /test/venv/bin/python3.13 %s %s\\n' "$TEST_OPTIONS" "$TEST_SCRIPT"
    fi
}
kill() { printf '%s\\n' "$*" >> "$TEST_HOME/killed"; }
lsof() { return 1; }
source "$TEST_HELPER"
"""
            result = subprocess.run(
                [BASH, "-c", command], env=environment, input=answer, text=True,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue(lock.exists(), result.stdout)
            self.assertEqual(lock.read_text(encoding="utf-8"), "1234")
            self.assertNotIn("Remove it?", result.stdout + result.stderr)
            return result.stdout, killed.read_text().splitlines() if killed.exists() else []

    def test_python_options_and_spaces_in_install_path_are_verified(self):
        for options in ("", "-u", "-B -u", "-X dev -W ignore -u", "--"):
            with self.subTest(options=options):
                output, killed = self.run_helper(options=options, answer="n")
                self.assertIn("Found 1 verified Audio Toggle instance(s)", output)
                self.assertEqual(killed, [])

    def test_no_matching_process_does_not_remove_the_macos_lockfile(self):
        output, killed = self.run_helper(running=False)
        self.assertIn("No Python processes", output)
        self.assertEqual(killed, [])

    def test_unverified_process_does_not_remove_the_macos_lockfile(self):
        output, killed = self.run_helper(verified=False)
        self.assertIn("No verified Audio Toggle instances", output)
        self.assertEqual(killed, [])

    def test_python_commands_and_modules_are_not_mistaken_for_script_execution(self):
        for options in ("-c", "-u -m", "-uc"):
            with self.subTest(options=options):
                output, killed = self.run_helper(options=options)
                self.assertIn("No verified Audio Toggle instances", output)
                self.assertEqual(killed, [])

    def test_stopping_a_verified_process_retains_the_macos_lockfile(self):
        output, killed = self.run_helper()
        self.assertIn("Stopped PID 1234", output)
        self.assertEqual(killed, ["1234"])


if __name__ == "__main__":
    unittest.main()
