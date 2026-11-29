"""Regression checks for portable settings and interrupted appliance restores."""
import base64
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

sys.path[:0] = [str(ROOT / "deploy/virtualbox/guest"), str(ROOT / "deploy")]
try:
    import server as portal
finally:
    del sys.path[:2]


original_configure = portal.configure


class CommissioningAndBackupTests(unittest.TestCase):
    def test_first_boot_portal_password(self):
        def credentials(password):
            return "Basic " + base64.b64encode(("admin:" + password).encode()).decode()

        for role in ("standalone", "vm1", "vm2", "cluster"):
            with self.subTest(role=role), tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
                root = Path(directory)
                stack.enter_context(patch.object(portal, "STATE", root))
                stack.enter_context(patch.object(portal, "SETTINGS", root / "settings.json"))
                configure = stack.enter_context(patch.object(portal, "configure"))
                commission = stack.enter_context(patch.object(portal.cluster, "commission"))
                stack.enter_context(patch.object(portal.cluster, "profile"))
                data = dict(role=role, days=7, grafana="GrafanaExample", address="10.77.0.1/24",
                            peer="10.77.0.2/24", step="prepare")
                route = "/api/ha" if role == "cluster" else "/api/setup"
                portal.password_file("admin")
                with self.assertRaisesRegex(ValueError, "portal administrator password"):
                    portal.action(route, data)
                configure.assert_not_called()
                commission.assert_not_called()
                data["portal_password"] = "PortalExample"
                portal.action(route, data)
                self.assertTrue(portal.authorized(credentials("PortalExample")))
                self.assertFalse(portal.authorized(credentials("admin")))
                self.assertFalse(portal.authorized(credentials("GrafanaExample")))
                self.assertNotIn("PortalExample", (root / "login").read_text())

    def test_legacy_and_custom_ports(self):
        cfg = {"role": "standalone", "days": 7}
        for extra in ({}, {"grafana_port": 3456}):
            self.assertEqual(portal.validate_node(cfg | extra), (None, None))
        for port in (False, "3000", 0, 65536, 9443):
            with self.assertRaises(ValueError):
                portal.validate_node(cfg | {"grafana_port": port})

    def test_credentials_never_return_and_require_reentry_for_new_bucket(self):
        policies = portal.backup_settings
        values = policies.DEFAULT | dict(s3=True, auth="keys", bucket="appliance-backups", region="us-east-1",
                                         access_key="example", secret_key="private")
        stored = policies.policy(values, {})
        public = policies.public(stored)
        self.assertTrue(public["has_credentials"])
        self.assertFalse({"access_key","secret_key","session_token"} & public.keys())
        self.assertEqual(policies.policy(public, stored), stored)
        with self.assertRaises(ValueError):
            policies.policy(public | {"bucket":"another-bucket"}, stored)
        local = policies.policy(public | {"s3":False}, stored)
        self.assertNotIn("secret_key", local)

    def test_failed_schedule_change_restores_policy(self):
        policies = portal.backup_settings
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            with patch.object(policies.subprocess, "run", side_effect=OSError("timer failed")):
                with self.assertRaises(OSError):
                    policies.update(directory, policies.DEFAULT | {"enabled":True})
            self.assertEqual(policies.read(directory), policies.DEFAULT)
            self.assertEqual((directory / "backup-policy.json").stat().st_mode & 0o777, 0o600)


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

    def test_standalone_has_one_store_and_no_peer_or_cluster_commands(self):
        cfg = {"role": "standalone", "days": 14}
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp)
            (app / "config/emulator/gateway").mkdir(parents=True)
            for name in ("compose.emulator.yaml", "config/emulator/gateway/haproxy.cfg"):
                (app / name).write_bytes((ROOT / name).read_bytes())
            (portal.STATE / "grafana-password").write_text("example")
            with patch.object(portal, "APP", app), patch.object(portal, "STACK", app / "stack.yaml"), patch.object(portal, "run") as host:
                original_configure(cfg)
                host.assert_not_called()
                spec = yaml.safe_load(portal.STACK.read_text())
                self.assertNotIn("storage2", spec["services"])
                self.assertNotIn("replica2", spec["volumes"])
                gateway = (app / "appliance-gateway.cfg").read_text()
                self.assertNotIn("vm2", gateway)
                self.assertIn("\nbackend first\n    server storage1 storage1:8428\n", gateway)
                self.assertEqual(spec["services"]["collector"]["environment"]["CXOP_STANDALONE"], "true")
                self.assertNotIn("VM2_HOST", spec["services"]["collector"]["environment"])
                self.assertEqual(portal.backup()["node"], cfg)
                with self.assertRaises(ValueError):
                    portal.restore(dict(portal.backup(), node=self.node))

    def test_cluster_validation_precedes_side_effects(self):
        cfg = {"node1":"cxop-a", "node2":"cxop-b", "local":"cxop-a", "dns":"service.example",
               "vip":"192.168.0.125/24", "timeout":"120s", "data_device":"/dev/disk/by-id/data",
               "sbd_device":"/dev/disk/by-id/fence"}
        self.assertEqual(portal.cluster.profile(cfg), cfg)
        for change in ({"node2":"cxop-a"}, {"sbd_device":cfg["data_device"]}, {"timeout":"0s"},
                       {"vip":"127.0.0.1/8"}, {"data_device":"/dev/sda"}):
            with self.assertRaises(ValueError):
                portal.cluster.profile(dict(cfg, **change))
        with patch.object(portal.cluster, "command") as cmd:
            with self.assertRaises(ValueError):
                portal.action("/api/ha", dict(cfg, step="prepare"))
            cmd.assert_not_called()
