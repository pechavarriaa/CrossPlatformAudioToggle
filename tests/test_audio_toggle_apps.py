import contextlib
import json
import subprocess
import sys
import types
import unittest
from unittest.mock import Mock, patch

import audio_toggle_apps
from audio_toggle_apps import (
    DEFAULT_LABELS, AudioError, TeamsController, UnsupportedAppUI,
    managed_app_settings, run_helper, sync_managed_apps,
)
from audio_toggle_core import Device, Profile


PROFILE = Profile("Headset", Device("Headphones", "output-uid", "1"), Device("Mic", "input-uid", "2"))


class AppManagerTests(unittest.TestCase):
    def test_management_is_off_by_default_and_never_starts_a_helper(self):
        with patch("audio_toggle_apps.subprocess.run") as run:
            results = sync_managed_apps(PROFILE, managed_app_settings({}))
        self.assertEqual(results, [])
        run.assert_not_called()

    def test_disabled_app_is_not_inspected(self):
        config = {"managed_apps": {"teams": {"enabled": False}}}
        with patch("audio_toggle_apps.subprocess.run") as run:
            self.assertEqual(sync_managed_apps(PROFILE, managed_app_settings(config)), [])
        run.assert_not_called()

    def test_invalid_or_unsupported_opt_in_is_rejected(self):
        for settings in (
            [], {"teams": True}, {"teams": {"enabled": "yes"}},
            {"other-app": {"enabled": True}}, {"teams": {"enabled": True, "labels": {"unknown": "X"}}},
        ):
            with self.subTest(settings=settings), self.assertRaises(AudioError):
                managed_app_settings({"managed_apps": settings})

    def test_device_aliases_are_data_and_a_success_requires_matching_readback(self):
        output = "Headphones \"Desk\"; don't execute"
        settings = managed_app_settings({"managed_apps": {
            "teams": {"enabled": True, "device_names": {PROFILE.output.uid: output}},
        }})
        reply = json.dumps({"status": "applied", "verified": True, "output": output, "input": "Mic"})
        with patch("audio_toggle_apps.subprocess.run", return_value=Mock(stdout=reply)) as run:
            result = sync_managed_apps(PROFILE, settings)[0]
        self.assertEqual(result.status, "applied")
        payload = json.loads(run.call_args.kwargs["input"])
        self.assertEqual(payload["output"], output)
        self.assertEqual(run.call_args.args[0][0], sys.executable)
        self.assertEqual(run.call_args.kwargs["timeout"], 25)
        self.assertNotIn("shell", run.call_args.kwargs)

    def test_unverified_or_wrong_app_selection_is_a_failure(self):
        for reply in (
            {"status": "applied", "verified": False, "output": "Headphones", "input": "Mic"},
            {"status": "applied", "verified": True, "output": "Wrong device", "input": "Mic"},
            {"status": "applied", "verified": True, "output": "Headphones", "input": "Wrong mic"},
            [],
        ):
            with self.subTest(reply=reply):
                with patch("audio_toggle_apps.subprocess.run", return_value=Mock(stdout=json.dumps(reply))):
                    result = sync_managed_apps(PROFILE, {"teams": {"enabled": True}})[0]
            self.assertEqual(result.status, "failed")

    def test_nonrunning_app_is_reported_as_skipped_not_updated(self):
        with patch("audio_toggle_apps.subprocess.run", return_value=Mock(stdout='{"status":"not_running"}')):
            result = sync_managed_apps(PROFILE, {"teams": {"enabled": True}})[0]
        self.assertEqual(result.status, "skipped")
        self.assertIn("not launched", result.detail)

    def test_timeout_warns_about_possible_partial_app_changes(self):
        with patch("audio_toggle_apps.subprocess.run", side_effect=subprocess.TimeoutExpired("helper", 25)):
            result = sync_managed_apps(PROFILE, {"teams": {"enabled": True}})[0]
        self.assertEqual(result.status, "failed")
        self.assertIn("partially changed", result.detail)

    def test_no_microphone_change_is_requested_for_output_only_profiles(self):
        profile = Profile("Output only", PROFILE.output, None)
        reply = '{"status":"applied","verified":true,"output":"Headphones","input":null}'
        with patch("audio_toggle_apps.subprocess.run", return_value=Mock(stdout=reply)) as run:
            result = sync_managed_apps(profile, {"teams": {"enabled": True}})[0]
        self.assertIsNone(json.loads(run.call_args.kwargs["input"])["input"])
        self.assertEqual(result.status, "applied")


class Node:
    def __init__(self, role, title="", value=None, description="", children=None):
        self.attributes = {
            "AXRole": role, "AXTitle": title, "AXValue": value, "AXDescription": description,
        }
        self.children = children or []
        self.action = None


class FakeAccessibility:
    def __init__(self, labels=None):
        self.labels = {**DEFAULT_LABELS, **(labels or {})}
        self.selections = []
        self.duplicate_output = False
        self.fail_microphone_once = False
        self.settings_open = True
        self.window = Node("AXWindow", self.labels["settings"] + " | Microsoft Teams")
        self.controls = {
            "speaker": Node("AXPopUpButton", value="Old speakers", description=self.labels["speaker"]),
            "microphone": Node("AXComboBox", value="Old mic", description=self.labels["microphone"]),
        }
        self.window.children = [
            Node("AXList", children=[Node("AXRow", self.labels["devices"])]),
            *self.controls.values(),
        ]
        for kind, control in self.controls.items():
            control.action = lambda kind=kind: self.open_menu(kind)
        self.settings_item = Node("AXMenuItem", self.labels["settings"] + "...")
        self.settings_item.action = lambda: setattr(self, "settings_open", True)
        self.menu = Node("AXMenuBar", children=[self.settings_item])

    def get(self, node, attribute):
        if node is None:
            return None
        return node.children if attribute == "AXChildren" else node.attributes.get(attribute)

    def windows(self):
        return [self.window] if self.settings_open else []

    def menu_bar(self):
        return self.menu

    def press(self, node):
        if node.action:
            node.action()

    def cancel(self, control):
        control.children.clear()

    def open_menu(self, kind):
        control = self.controls[kind]
        names = ["Old speakers", "Headphones"] if kind == "speaker" else ["Old mic", "Mic"]
        if kind == "speaker" and self.duplicate_output:
            names.append("Headphones")
        options = []
        for name in names:
            option = Node("AXMenuItem", name)

            def choose(name=name):
                control.attributes["AXValue"] = name
                control.children.clear()
                self.selections.append((kind, name))
                if kind == "microphone" and name == "Mic" and self.fail_microphone_once:
                    self.fail_microphone_once = False
                    raise RuntimeError("The native UI failed after changing microphone.")

            option.action = choose
            options.append(option)
        control.children = [Node("AXMenu", children=options)]


class TeamsControllerTests(unittest.TestCase):
    def controller(self, api):
        controller = TeamsController(api, api.labels)
        controller._wait = lambda operation: operation()
        return controller

    def test_selects_and_verifies_both_custom_device_settings(self):
        api = FakeAccessibility()
        result = self.controller(api).apply("Headphones", "Mic")
        self.assertTrue(result["verified"])
        self.assertEqual(api.selections, [("speaker", "Headphones"), ("microphone", "Mic")])

    def test_optional_microphone_is_not_touched(self):
        api = FakeAccessibility()
        self.controller(api).apply("Headphones", None)
        self.assertEqual(api.selections, [("speaker", "Headphones")])
        self.assertEqual(api.controls["microphone"].attributes["AXValue"], "Old mic")

    def test_partial_native_failure_restores_both_previous_app_selections(self):
        api = FakeAccessibility()
        api.fail_microphone_once = True
        with self.assertRaisesRegex(AudioError, "Previous app selections retained"):
            self.controller(api).apply("Headphones", "Mic")
        self.assertEqual(api.controls["speaker"].attributes["AXValue"], "Old speakers")
        self.assertEqual(api.controls["microphone"].attributes["AXValue"], "Old mic")

    def test_duplicate_device_labels_fail_without_choosing_an_arbitrary_option(self):
        api = FakeAccessibility()
        api.duplicate_output = True
        with self.assertRaisesRegex(AudioError, "ambiguous"):
            self.controller(api).apply("Headphones", "Mic")
        self.assertEqual(api.selections, [])

    def test_does_not_click_unlabelled_or_unknown_layout_controls(self):
        api = FakeAccessibility()
        api.controls["speaker"].attributes["AXDescription"] = "Unrelated control"
        with self.assertRaises(AudioError):
            self.controller(api).apply("Headphones", "Mic")
        self.assertEqual(api.selections, [])

    def test_opens_settings_through_the_named_menu_not_global_keystrokes(self):
        api = FakeAccessibility()
        api.settings_open = False
        result = self.controller(api).apply("Headphones", None)
        self.assertTrue(api.settings_open)
        self.assertTrue(result["verified"])

    def test_label_overrides_support_localized_settings(self):
        api = FakeAccessibility({
            "settings": "Ajustes", "devices": "Dispositivos",
            "speaker": "Altavoz", "microphone": "Micr\u00f3fono",
        })
        self.assertTrue(self.controller(api).apply("Headphones", "Mic")["verified"])

    def test_settings_dialog_inside_main_window_is_an_allowed_context(self):
        api = FakeAccessibility()
        dialog = Node("AXGroup", "Settings", children=api.window.children)
        dialog.attributes["AXSubrole"] = "AXDialog"
        api.window = Node("AXWindow", "Microsoft Teams", children=[dialog])
        self.assertTrue(self.controller(api).apply("Headphones", None)["verified"])

    def test_ui_inspection_deadline_prevents_unbounded_or_unknown_actions(self):
        api = FakeAccessibility()
        with self.assertRaises(AudioError):
            TeamsController(api, timeout=0).apply("Headphones", "Mic")
        self.assertEqual(api.selections, [])


class NativeHelperBoundaryTests(unittest.TestCase):
    def workspace_modules(self, workspace):
        return {
            "objc": types.SimpleNamespace(autorelease_pool=contextlib.nullcontext),
            "AppKit": types.SimpleNamespace(
                NSApplicationActivateIgnoringOtherApps=2,
                NSWorkspace=types.SimpleNamespace(sharedWorkspace=lambda: workspace),
            ),
        }

    def test_not_running_never_requests_accessibility_or_starts_teams(self):
        workspace = Mock()
        workspace.runningApplications.return_value = []
        with patch.dict(sys.modules, self.workspace_modules(workspace)):
            with patch("audio_toggle_apps.MacAccessibility") as accessibility:
                self.assertEqual(run_helper("teams", {"output": "Headphones"}), {"status": "not_running"})
        accessibility.assert_not_called()
        workspace.frontmostApplication.assert_not_called()

    def test_permission_denial_does_not_activate_or_modify_the_app(self):
        application = Mock()
        application.bundleIdentifier.return_value = "com.microsoft.teams2"
        workspace = Mock()
        workspace.runningApplications.return_value = [application]
        api = Mock()
        api.ax.AXIsProcessTrustedWithOptions.return_value = False
        with patch.dict(sys.modules, self.workspace_modules(workspace)):
            with patch("audio_toggle_apps.MacAccessibility", return_value=api):
                with self.assertRaisesRegex(AudioError, "Accessibility"):
                    run_helper("teams", {"output": "Headphones"})
        application.activateWithOptions_.assert_not_called()

    def test_focus_is_restored_only_if_the_user_has_not_changed_apps(self):
        for user_changed_apps in (False, True):
            with self.subTest(user_changed_apps=user_changed_apps):
                application, previous, other = Mock(), Mock(), Mock()
                application.bundleIdentifier.return_value = "com.microsoft.teams2"
                application.processIdentifier.return_value = 10
                previous.processIdentifier.return_value = 20
                other.processIdentifier.return_value = 30
                workspace = Mock()
                workspace.runningApplications.return_value = [application]
                workspace.frontmostApplication.side_effect = [
                    previous, other if user_changed_apps else application,
                ]
                api = Mock()
                api.ax.AXIsProcessTrustedWithOptions.return_value = True
                with patch.dict(sys.modules, self.workspace_modules(workspace)):
                    with patch("audio_toggle_apps.MacAccessibility", return_value=api):
                        with patch("audio_toggle_apps.TeamsController"):
                            run_helper("teams", {"output": "Headphones"})
                if user_changed_apps:
                    previous.activateWithOptions_.assert_not_called()
                else:
                    previous.activateWithOptions_.assert_called_once_with(2)

    @unittest.skipUnless(sys.platform == "darwin", "Native macOS integration smoke test")
    def test_native_helper_does_not_launch_a_nonrunning_teams_client(self):
        from AppKit import NSWorkspace
        if any(
            app.bundleIdentifier() in ("com.microsoft.teams2", "com.microsoft.teams")
            for app in NSWorkspace.sharedWorkspace().runningApplications()
        ):
            self.skipTest("Do not interact with an existing Teams session during automated tests.")
        helper = str(audio_toggle_apps.__file__)
        completed = subprocess.run(
            [sys.executable, helper, "--sync", "teams"],
            input='{"output":"Unused test device","input":null}',
            capture_output=True, text=True, check=True, timeout=25,
        )
        self.assertEqual(json.loads(completed.stdout), {"status": "not_running"})


if __name__ == "__main__":
    unittest.main()
