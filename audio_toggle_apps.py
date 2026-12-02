"""Opt-in app-specific audio adapters; macOS imports are confined to the helper."""

import json
import subprocess
import sys
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path

from audio_toggle_core import AudioError


SUPPORTED_APPS = {"teams": "Microsoft Teams"}
TEAMS_BUNDLE_IDS = ("com.microsoft.teams2", "com.microsoft.teams")
DEFAULT_LABELS = {
    "settings": "Settings",
    "devices": "Devices",
    "speaker": "Speaker",
    "microphone": "Microphone",
}


@dataclass(frozen=True)
class AppSyncResult:
    app: str
    status: str
    detail: str


def managed_app_settings(config):
    settings = config.get("managed_apps", {})
    if not isinstance(settings, dict):
        raise AudioError("'managed_apps' must be an object.")
    enabled = {}
    for app_id, options in settings.items():
        if not isinstance(options, dict) or not isinstance(options.get("enabled", False), bool):
            raise AudioError(f"Invalid managed-app settings for {app_id}.")
        if not options.get("enabled", False):
            continue
        if app_id not in SUPPORTED_APPS:
            raise AudioError(f"No audio adapter is installed for '{app_id}'. Disable it in managed_apps.")
        for field in ("labels", "device_names"):
            mapping = options.get(field, {})
            if not isinstance(mapping, dict) or any(
                not isinstance(key, str) or not key or not isinstance(value, str) or not value.strip()
                for key, value in mapping.items()
            ):
                raise AudioError(f"Invalid {field} for {SUPPORTED_APPS[app_id]}.")
        if options.get("labels", {}).keys() - DEFAULT_LABELS.keys():
            raise AudioError(f"Unknown control labels for {SUPPORTED_APPS[app_id]}.")
        enabled[app_id] = options
    return enabled


def sync_managed_apps(profile, settings):
    results = []
    for app_id, options in settings.items():
        app_name = SUPPORTED_APPS[app_id]
        names = options.get("device_names", {})
        output = names.get(profile.output.uid, profile.output.name)
        input_name = names.get(profile.input.uid, profile.input.name) if profile.input else None
        payload = {
            "output": output, "input": input_name,
            "labels": {**DEFAULT_LABELS, **options.get("labels", {})},
        }
        try:
            completed = subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), "--sync", app_id],
                input=json.dumps(payload), capture_output=True, text=True,
                encoding="utf-8", check=True, timeout=25,
            )
            reply = json.loads(completed.stdout)
            if not isinstance(reply, dict):
                raise ValueError("adapter response must be an object")
            if reply.get("status") == "not_running":
                results.append(AppSyncResult(app_name, "skipped", "not running; not launched"))
            elif (
                reply.get("status") == "applied" and reply.get("verified") is True
                and reply.get("output") == output and reply.get("input") == input_name
            ):
                results.append(AppSyncResult(app_name, "applied", "device settings verified"))
            else:
                detail = reply.get("error") or "Adapter did not verify the requested device settings."
                results.append(AppSyncResult(app_name, "failed", str(detail)))
        except subprocess.TimeoutExpired:
            results.append(AppSyncResult(
                app_name, "failed", "App synchronization timed out; device settings may be partially changed. "
                "Check the app's devices manually.",
            ))
        except (OSError, ValueError, subprocess.CalledProcessError) as error:
            detail = error.stderr if isinstance(error, subprocess.CalledProcessError) else str(error)
            results.append(AppSyncResult(app_name, "failed", f"Adapter failed: {detail}"))
    return results


class UnsupportedAppUI(AudioError):
    pass


class TeamsController:
    def __init__(self, accessibility, labels=None, timeout=20):
        self.api = accessibility
        self.labels = {**DEFAULT_LABELS, **(labels or {})}
        self.deadline = time.monotonic() + timeout

    def _walk(self, roots):
        queue = deque((root, 0) for root in roots)
        visited = 0
        while queue:
            if time.monotonic() >= self.deadline or visited >= 2000:
                raise UnsupportedAppUI("Teams UI inspection reached its safety limit.")
            node, depth = queue.popleft()
            visited += 1
            yield node
            if depth < 40:
                queue.extend((child, depth + 1) for child in self.api.get(node, "AXChildren") or [])

    def _names(self, node):
        names = [
            self.api.get(node, "AXTitle"), self.api.get(node, "AXDescription"),
        ]
        label = self.api.get(node, "AXTitleUIElement")
        if label is not None:
            names.extend([self.api.get(label, "AXValue"), self.api.get(label, "AXTitle")])
        return {name.strip() for name in names if isinstance(name, str) and name.strip()}

    def _unique(self, roots, label, roles):
        matches = [
            node for node in self._walk(roots)
            if self.api.get(node, "AXRole") in roles and label in self._names(node)
        ]
        if len(matches) != 1:
            raise UnsupportedAppUI(
                f"Teams control '{label}' is missing or ambiguous. "
                "This Teams layout/language is not supported; configure its devices manually."
            )
        return matches[0]

    def _wait(self, operation):
        last_error = None
        stop = min(self.deadline, time.monotonic() + 3)
        while time.monotonic() < stop:
            try:
                return operation()
            except UnsupportedAppUI as error:
                last_error = error
                time.sleep(0.15)
        raise last_error or UnsupportedAppUI("Teams did not expose its device settings.")

    def _settings_window(self):
        label = self.labels["settings"].casefold()
        all_windows = self.api.windows()
        windows = [
            window for window in all_windows
            if any(label in name.casefold() for name in self._names(window))
        ]
        if not windows:
            windows = [
                node for node in self._walk(all_windows)
                if (
                    self.api.get(node, "AXRole") == "AXSheet"
                    or self.api.get(node, "AXSubrole") == "AXDialog"
                )
                and any(label in name.casefold() for name in self._names(node))
            ]
        if len(windows) != 1:
            raise UnsupportedAppUI("Cannot identify a unique Teams Settings window.")
        return windows[0]

    def open_devices(self):
        try:
            window = self._settings_window()
        except UnsupportedAppUI:
            label = self.labels["settings"]
            names = (label + "...", label + "\u2026", label)
            items = [
                node for node in self._walk([self.api.menu_bar()])
                if self.api.get(node, "AXRole") == "AXMenuItem"
                and any(name in self._names(node) for name in names)
            ]
            if len(items) != 1:
                raise UnsupportedAppUI(
                    "Cannot identify Teams' Settings menu. Open Settings > Devices manually and retry."
                )
            self.api.press(items[0])
            window = self._wait(self._settings_window)
        try:
            self._control(window, "speaker")
        except UnsupportedAppUI:
            devices = self._unique(
                [window], self.labels["devices"],
                {"AXButton", "AXRadioButton", "AXRow", "AXTab", "AXLink"},
            )
            self.api.press(devices)
            self._wait(lambda: self._control(window, "speaker"))
        return window

    def _control(self, window, kind):
        return self._unique(
            [window], self.labels[kind], {"AXPopUpButton", "AXComboBox"},
        )

    def _selected(self, window, kind):
        control = self._control(window, kind)
        value = self.api.get(control, "AXValue")
        if not isinstance(value, str) or not value.strip():
            candidates = self._names(control) - {self.labels[kind]}
            if len(candidates) != 1:
                raise UnsupportedAppUI(f"Cannot read Teams' selected {kind}.")
            value = candidates.pop()
        return value.strip()

    def _select(self, window, kind, name):
        control = self._control(window, kind)
        self.api.press(control)
        try:
            def option():
                matches = []
                queue = deque([(window, False)])
                visited = 0
                while queue:
                    if time.monotonic() >= self.deadline or visited >= 2000:
                        raise UnsupportedAppUI("Teams device menu reached its safety limit.")
                    node, in_menu = queue.popleft()
                    visited += 1
                    role = self.api.get(node, "AXRole")
                    in_menu = in_menu or role in {"AXMenu", "AXList", "AXTable"}
                    if (
                        in_menu and role in {"AXMenuItem", "AXRadioButton", "AXRow", "AXCell"}
                        and name in self._names(node)
                    ):
                        matches.append(node)
                    queue.extend(
                        (child, in_menu) for child in self.api.get(node, "AXChildren") or []
                    )
                if len(matches) != 1:
                    raise UnsupportedAppUI(f"Teams device option '{name}' is missing or ambiguous.")
                return matches[0]

            self.api.press(self._wait(option))
        except Exception:
            try:
                self.api.cancel(control)
            except Exception:
                pass
            raise

        def verify():
            if self._selected(window, kind) != name:
                raise UnsupportedAppUI(f"Teams did not select {kind} '{name}'.")
            return True

        self._wait(verify)

    def apply(self, output, input_name):
        window = self.open_devices()
        desired = {"speaker": output}
        if input_name is not None:
            desired["microphone"] = input_name
        previous = {kind: self._selected(window, kind) for kind in desired}
        attempted = False
        try:
            for kind, name in desired.items():
                attempted = True
                self._select(window, kind, name)
            for kind, name in desired.items():
                if self._selected(window, kind) != name:
                    raise UnsupportedAppUI(f"Teams changed its {kind} unexpectedly.")
        except Exception as error:
            failures = []
            if attempted:
                # Reserve a separate, bounded recovery window.
                self.deadline = time.monotonic() + 4
                for kind, name in reversed(list(previous.items())):
                    try:
                        if self._selected(window, kind) != name:
                            self._select(window, kind, name)
                    except Exception as restore_error:
                        failures.append(str(restore_error))
                for kind, name in previous.items():
                    try:
                        if self._selected(window, kind) != name:
                            raise UnsupportedAppUI(f"Teams' previous {kind} was not restored.")
                    except Exception as restore_error:
                        failures.append(str(restore_error))
            recovery = (
                " App settings may be partially changed; check Teams manually."
                if failures else " Previous app selections retained."
            )
            raise AudioError(str(error) + recovery) from error
        return {"status": "applied", "verified": True, "output": output, "input": input_name}


class MacAccessibility:
    def __init__(self, application):
        import ApplicationServices
        self.ax = ApplicationServices
        self.application = application
        self.root = self.ax.AXUIElementCreateApplication(application.processIdentifier())
        self.ax.AXUIElementSetMessagingTimeout(self.root, 0.5)

    def get(self, element, attribute):
        if element is None:
            return None
        error, value = self.ax.AXUIElementCopyAttributeValue(element, attribute, None)
        return value if error == 0 else None

    def windows(self):
        return self.get(self.root, "AXWindows") or []

    def menu_bar(self):
        return self.get(self.root, "AXMenuBar")

    def press(self, element):
        if self.get(element, "AXEnabled") is False:
            raise UnsupportedAppUI("A Teams device control is disabled.")
        if self.ax.AXUIElementPerformAction(element, "AXPress") != 0:
            raise UnsupportedAppUI("Teams refused the device-settings action.")

    def cancel(self, element):
        self.ax.AXUIElementPerformAction(element, "AXCancel")


def run_helper(app_id, payload):
    import objc
    from AppKit import NSApplicationActivateIgnoringOtherApps, NSWorkspace

    with objc.autorelease_pool():
        workspace = NSWorkspace.sharedWorkspace()
        applications = [
            app for app in workspace.runningApplications()
            if app.bundleIdentifier() in TEAMS_BUNDLE_IDS
        ]
        if not applications:
            return {"status": "not_running"}
        if len(applications) != 1:
            raise AudioError("Multiple Teams clients are running. Quit the unused client and retry.")
        if app_id != "teams":
            raise AudioError("Unsupported app adapter.")
        api = MacAccessibility(applications[0])
        if not api.ax.AXIsProcessTrustedWithOptions({api.ax.kAXTrustedCheckOptionPrompt: True}):
            raise AudioError(
                "Allow the Audio Toggle Python executable in System Settings > "
                "Privacy & Security > Accessibility, then retry."
            )
        previous_app = workspace.frontmostApplication()
        try:
            if not applications[0].activateWithOptions_(NSApplicationActivateIgnoringOtherApps):
                raise AudioError("Could not activate Teams. Open Settings > Devices and retry.")
            return TeamsController(api, payload.get("labels")).apply(
                payload["output"], payload.get("input"),
            )
        finally:
            frontmost = workspace.frontmostApplication()
            if (
                previous_app is not None and frontmost is not None
                and frontmost.processIdentifier() == applications[0].processIdentifier()
                and previous_app.processIdentifier() != applications[0].processIdentifier()
            ):
                previous_app.activateWithOptions_(NSApplicationActivateIgnoringOtherApps)


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "--sync" or sys.argv[2] not in SUPPORTED_APPS:
        sys.exit("This module is an internal managed-app helper.")
    try:
        result = run_helper(sys.argv[2], json.load(sys.stdin))
    except Exception as error:
        result = {"status": "failed", "error": str(error)}
    print(json.dumps(result), flush=True)
