import json
import plistlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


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


if __name__ == "__main__":
    unittest.main()
