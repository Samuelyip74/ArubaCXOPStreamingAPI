"""Regression checks for portable settings and interrupted appliance restores."""
import copy
import json
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
try:
    import yaml
except ModuleNotFoundError:
    raise unittest.SkipTest("Appliance tests require the guest dependency python3-yaml.")

sys.path.insert(0, str(ROOT / "deploy/virtualbox/guest"))
try:
    import server as portal
finally:
    sys.path.pop(0)


class RestoreTests(unittest.TestCase):
    def setUp(self):
        stack = self.enterContext(ExitStack())
        directory = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        for name, path in {"STATE": directory, "SETTINGS": directory / "settings.json",
                           "MANIFEST": directory / "workspace.json",
                           "TEMPLATE": ROOT / "config/emulator/workspaces.json"}.items():
            stack.enter_context(patch.object(portal, name, path))
        self.node = {"role": "vm1", "address": "10.77.0.1/24", "peer": "10.77.0.2/24", "days": 7}
        portal.save(portal.SETTINGS, json.dumps(self.node))
        self.compose = stack.enter_context(patch.object(portal, "compose"))
        self.configure = stack.enter_context(patch.object(portal, "configure", side_effect=self.configure_node))

    @staticmethod
    def configure_node(cfg):
        portal.save(portal.SETTINGS, json.dumps(cfg))

    def test_reject_wrong_role_or_modified_endpoint_before_any_change(self):
        before = portal.backup()
        for case in ("role", "endpoint"):
            data = copy.deepcopy(before)
            if case == "role":
                data["node"]["role"] = "vm2"
            else:
                data["workspace"] = json.loads(portal.TEMPLATE.read_text())
                data["workspace"][0]["inventory_url"] = "https://example.invalid/"
            with self.assertRaises(ValueError):
                portal.restore(data)
        self.configure.assert_not_called()
        self.compose.assert_not_called()
        self.assertEqual(before, portal.backup())

    def test_restore_and_restart_recovery(self):
        before = portal.backup()
        changed = copy.deepcopy(before)
        changed["node"]["days"] = 14
        changed["workspace"] = json.loads(portal.TEMPLATE.read_text())
        portal.restore(changed)
        self.assertEqual(changed, portal.backup())
        self.assertEqual(before, json.loads((portal.STATE / "before-restore.json").read_text()))
        portal.save(portal.STATE / "restore-pending.json", json.dumps(before))
        portal.recover_restore()
        self.assertEqual(before, portal.backup())
        self.compose.assert_called_with("down")
        self.assertFalse((portal.STATE / "restore-pending.json").exists())

    def test_failure_reapplies_previous_configuration(self):
        before = portal.backup()
        self.configure.side_effect = [RuntimeError("apply failed"), None]
        with self.assertRaisesRegex(RuntimeError, "apply failed"):
            portal.restore(dict(before, workspace=json.loads(portal.TEMPLATE.read_text())))
        self.assertEqual(before, portal.backup())
        self.assertEqual(self.configure.call_count, 2)

    def test_mixed_import_preserves_other_workspaces_and_isolates_credentials(self):
        self.configure.side_effect = None
        template = json.loads(portal.TEMPLATE.read_text())[0]
        live = {"id": "campus", "inventory_url": "https://campus.example.test/aps"}
        with patch.object(portal.workspaces.os, "chown"):
            portal.manage_workspace({"manifest": [live, template],
                                     "credentials": {"campus": {"inventory-token": "test-token"}}}, False)
            refs = portal.workspaces.bindings(portal.STATE)
            self.assertEqual(set(refs), {"campus"})
            self.assertNotIn("test-token", json.dumps(portal.backup()))
            portal.manage_workspace({"manifest": template}, False)
            self.assertEqual(portal.backup()["workspace"], [live, template])
            with self.assertRaisesRegex(ValueError, "Supply inventory-token"):
                portal.manage_workspace({"manifest": dict(live, inventory_url="https://changed.example.test/aps")}, False)
            self.assertEqual(refs, portal.workspaces.bindings(portal.STATE))
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                portal.manage_workspace({"manifest": [live, live]}, False)
            spec = yaml.safe_load((ROOT / "compose.emulator.yaml").read_text())
            portal.workspaces.render(spec, ROOT, portal.STATE, [live, template], template)
            collector = spec["services"]["collector-campus"]
            self.assertEqual(collector["environment"]["CXOP_WORKSPACE"], "campus")
            self.assertNotIn("test-token", json.dumps(collector))
            self.assertIn("collector", spec["services"])

    def test_service_control_rejects_unconfigured_targets(self):
        stack = portal.STATE / "compose.yaml"
        stack.write_text("services: {grafana: {}, init: {}}")
        with patch.object(portal.operations, "output") as call:
            for service, operation in (("init", "restart"), ("grafana", "reload"), ("unknown", "restart")):
                with self.assertRaises(ValueError):
                    portal.operations.control(stack, service, operation)
            call.assert_not_called()
            portal.operations.control(stack, "grafana", "restart")
            self.assertEqual(call.call_args.args[-2:], ("restart", "grafana"))

    def test_failed_credential_rotation_restores_previous_binding(self):
        source = {"id": "school", "inventory_url": "https://school.example.test/aps"}
        self.configure.side_effect = None
        def apply(token):
            portal.manage_workspace({"manifest": source, "credentials": {"school": {"inventory-token": token}}}, False)
        with patch.object(portal.workspaces.os, "chown"):
            apply("first-token")
            refs = portal.workspaces.bindings(portal.STATE)
            self.configure.side_effect = [RuntimeError("compose failed"), None]
            with self.assertRaisesRegex(RuntimeError, "compose failed"):
                apply("replacement-token")
            self.assertEqual(refs, portal.workspaces.bindings(portal.STATE))
            directory = portal.workspaces.config_dir(portal.STATE, source, refs)
            self.assertEqual((directory / "inventory-token").read_text(), "first-token")
            self.assertEqual(list(directory.parent.iterdir()), [directory])
            self.assertFalse((portal.STATE / "workspace-pending.json").exists())
