"""Verified Linux-only shutdown for this installation, without broad pkill."""

import argparse
import os
import re
import select
import signal
import sys
import time
from pathlib import Path


def python_script(arguments):
    index = 1
    while index < len(arguments):
        argument = arguments[index]
        if argument in ("-c", "-m") or argument.startswith(("-c", "-m")):
            return None
        if argument == "--":
            index += 1
            return arguments[index] if index < len(arguments) else None
        if argument in ("-W", "-X", "--check-hash-based-pycs"):
            index += 2
        elif argument.startswith("-"):
            index += 1
        else:
            return argument
    return None


def process_identity(directory, script):
    try:
        if directory.stat().st_uid != os.getuid():
            return None
        executable = (directory / "exe").resolve(strict=True).name
        if not re.fullmatch(r"python(?:\d+(?:\.\d+)*)?(?:-dbg)?", executable):
            return None
        arguments = (directory / "cmdline").read_bytes().rstrip(b"\0").decode().split("\0")
        candidate = python_script(arguments)
        if not candidate:
            return None
        path = Path(candidate)
        if not path.is_absolute():
            path = (directory / "cwd").resolve(strict=True) / path
        if path.resolve() != script:
            return None
        fields = (directory / "stat").read_text().rpartition(")")[2].split()
        return fields[19]
    except (FileNotFoundError, ProcessLookupError, PermissionError, UnicodeError, IndexError):
        return None


def stop_installation(script, timeout=15):
    script = Path(script).resolve()
    targets = []
    try:
        for directory in Path("/proc").iterdir():
            if not directory.name.isdecimal() or int(directory.name) == os.getpid():
                continue
            identity = process_identity(directory, script)
            if identity is None:
                continue
            if not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal"):
                raise RuntimeError("Safe shutdown needs Linux pidfd support. Quit Audio Toggle manually and retry.")
            try:
                descriptor = os.pidfd_open(int(directory.name))
            except ProcessLookupError:
                continue
            if process_identity(directory, script) != identity:
                os.close(descriptor)
                continue
            targets.append(descriptor)
        for descriptor in targets:
            try:
                signal.pidfd_send_signal(descriptor, signal.SIGTERM)
            except ProcessLookupError:
                pass
        deadline = time.monotonic() + timeout
        for descriptor in targets:
            poller = select.poll()
            poller.register(descriptor, select.POLLIN)
            if not poller.poll(max(0, int((deadline - time.monotonic()) * 1000))):
                raise RuntimeError("Audio Toggle is still finishing an operation. Quit it and retry; no files were removed.")
        if any(
            process_identity(directory, script) is not None
            for directory in Path("/proc").iterdir()
            if directory.name.isdecimal() and int(directory.name) != os.getpid()
        ):
            raise RuntimeError("A new Audio Toggle process started. Quit it and retry.")
    finally:
        for descriptor in targets:
            os.close(descriptor)


def desktop_entry(python, script):
    def quote(value):
        value = str(value)
        if any(ord(character) < 32 for character in value):
            raise RuntimeError("Desktop entry paths must not contain control characters.")
        value = value.replace("%", "%%")
        for character in ('\\', '"', '`', '$'):
            value = value.replace(character, "\\" + character)
        return ('"' + value + '"').replace("\\", "\\\\")

    return (
        "[Desktop Entry]\nType=Application\nName=Audio Toggle\n"
        "Comment=Toggle between audio profiles\n"
        f"Exec={quote(python)} {quote(script)}\n"
        "Icon=audio-volume-high\nTerminal=false\nCategories=AudioVideo;Audio;\n"
        "StartupNotify=false\nX-GNOME-Autostart-enabled=true\n"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--stop", type=Path)
    modes.add_argument("--desktop", nargs=2, metavar=("PYTHON", "SCRIPT"))
    args = parser.parse_args()
    try:
        if args.stop:
            stop_installation(args.stop)
        else:
            print(desktop_entry(*args.desktop), end="")
        return 0
    except (OSError, RuntimeError) as error:
        print(f"Cannot safely stop Audio Toggle: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
