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
    import appliance_agent as agent
    import san
finally:
    del sys.path[:2]


original_configure = portal.configure


class HandoffTests(unittest.TestCase):
    def setUp(self):
        patches = ExitStack()
        self.addCleanup(patches.close)
        root = Path(patches.enter_context(tempfile.TemporaryDirectory()))
        self.disk = root / "disk"
        patches.enter_context(patch.object(portal.handoff, "ROOT", self.disk))
        self.health = patches.enter_context(patch.object(portal.handoff, "wait_for_grafana"))
        self.mounted = False
        patches.enter_context(patch.object(portal.handoff, "mounted", lambda cfg: self.mounted))

        def mount(operation, *args):
            self.assertIn(operation, ("mount", "umount"))
            self.mounted = operation == "mount"

        patches.enter_context(patch.object(portal, "run", mount))
        patches.enter_context(patch.object(portal.os, "chown", create=True))
        self.compose = patches.enter_context(patch.object(portal, "compose"))
        for key, path in {"APP": root, "STATE": root, "SETTINGS": root/"settings.json",
                          "STACK": root/"stack.yml", "PENDING": root/"pending",
                          "TEMPLATE": ROOT/"config/emulator/workspaces.json"}.items():
            patches.enter_context(patch.object(portal, key, path))
        for name in ("compose.emulator.yaml", "config/emulator/gateway/haproxy.cfg",
                     "config/emulator/storage/scrape.yml"):
            (root/name).parent.mkdir(exist_ok=True, parents=True)
            (root/name).write_bytes((ROOT/name).read_bytes())
        self.data = dict(role="handoff", initial="active", uuid="01234567-abcd-1234-abcd-0123456789ab",
                         portal_password="PortalExample", grafana="GrafanaExample", days=7, grafana_port=3456)
        self.start = dict(operation="start", confirmed=True)
        self.release = dict(operation="release", confirmed=True)

    def test_active_first_and_standby_takeover(self):
        portal.action("/api/setup", self.data)
        self.compose.assert_not_called()
        with self.assertRaises(ValueError):
            portal.action("/api/import", {})
        with self.assertRaises(ValueError):
            portal.action("/api/handoff", {"operation": "start"})
        portal.action("/api/handoff", self.start)
        services = yaml.safe_load(portal.STACK.read_text())["services"]
        initial_gateway = services["gateway"]["labels"]
        self.health.assert_called_once_with(3456, portal.CERT)
        self.assertNotIn("collector", services)
        self.assertEqual(services["grafana"]["ports"], ["3456:3000"])
        self.assertIn(f"{self.disk}/grafana_data:/var/lib/grafana", services["grafana"]["volumes"])
        self.assertIn(f"{self.disk}/replica1:/storage", services["storage1"]["volumes"])
        portal.action("/api/import", {})
        self.assertTrue((self.disk/"workspace.json").exists())
        after = yaml.safe_load(portal.STACK.read_text())["services"]
        self.assertNotEqual(initial_gateway, after["gateway"]["labels"])
        owner = portal.state()
        self.compose.side_effect = RuntimeError("stop failed")
        with self.assertRaises(RuntimeError):
            portal.action("/api/handoff", self.release)
        self.assertTrue(portal.handoff.owns(owner))
        self.compose.side_effect = None
        portal.action("/api/handoff", self.release)
        self.assertFalse(self.mounted)
        self.assertFalse(portal.STACK.exists())
        portal.SETTINGS.unlink()
        portal.action("/api/setup", self.data | {"initial": "standby"})
        portal.action("/api/handoff", self.start)
        self.assertTrue(portal.handoff.owns(portal.state()))
        self.assertFalse(portal.handoff.owns(owner))
        services = yaml.safe_load(portal.STACK.read_text())["services"]
        self.assertEqual(services["collector"]["environment"]["CXOP_STANDALONE"], "true")
        self.assertTrue(all(s["restart"] == "no" for s in services.values()))
        self.assertNotIn("storage2", services)

    def test_reject_empty_standby_wrong_profile_and_unreleased_disk(self):
        with self.assertRaises(ValueError):
            portal.action("/api/setup", self.data | {"uuid": "../disk"})
        portal.action("/api/setup", self.data | {"initial": "standby"})
        with self.assertRaisesRegex(ValueError, "Only Active"):
            portal.action("/api/handoff", self.start)
        standby = portal.state()
        active = standby | {"node_id": "different", "initial": "active"}
        portal.handoff.claim(active, portal.run, portal.save)
        for cfg in (standby, standby | {"days": 30}):
            with self.assertRaises(ValueError):
                portal.handoff.claim(cfg, portal.run, portal.save)
        self.assertTrue(portal.handoff.owns(active))
        self.compose.assert_not_called()

    def test_unhealthy_grafana_allows_release_but_blocks_workspace(self):
        portal.action("/api/setup", self.data)
        self.health.side_effect = ValueError("Grafana unavailable")
        with self.assertRaisesRegex(ValueError, "Grafana unavailable"):
            portal.action("/api/handoff", self.start)
        self.assertEqual(portal.state()["phase"], "ready")
        self.assertTrue(portal.handoff.owns(portal.state()))
        with self.assertRaisesRegex(ValueError, "running owner"):
            portal.action("/api/import", {})
        portal.action("/api/handoff", self.release)
        self.assertFalse(self.mounted)

    def test_live_sites(self):
        source = {"id": "campus", "inventory_url": "https://example.org/aps"}
        env = portal.workspaces.environment(source | {"site_ids": ["1", "2"]})
        self.assertEqual(env["CXOP_INVENTORY_SITE_IDS"], "1,2")
        for invalid in ("1", ["a", "a"], [""], ["$PORT"]):
            with self.assertRaises(ValueError):
                portal.workspaces.environment(source | {"site_ids": invalid})


class PacemakerApplianceTests(unittest.TestCase):
    def setUp(self):
        self.data = dict(role="san", initial="active", node1="alpha", node2="beta",
                         ip1="192.0.2.1", ip2="192.0.2.2", vip="192.0.2.3/24", dns="service.example.org",
                         portal="192.0.2.4", target="iqn.2026-01.org.example:ha",
                         data_device="/dev/disk/by-id/scsi-data", sbd_device="/dev/disk/by-id/scsi-sbd",
                         days=14, grafana_port=3000, watchdog="/dev/watchdog", timeout="120s")
        self.active = san.settings(self.data) | dict(uuid="shared", phase="registered")
        self.standby = san.settings(self.data | dict(initial="standby")) | dict(uuid="shared", phase="prepared")
        self.join = dict(step="join", confirmed=True, password="example-password",
                         watchdog="/dev/watchdog", signature=san.signature(self.standby))

    def test_matching_profiles_and_invalid_inputs(self):
        self.assertEqual(san.signature(self.active), san.signature(self.standby))
        self.assertNotEqual(san.signature(self.active), san.signature(self.standby | dict(uuid="wrong")))
        for bad in [dict(initial="other"), dict(ip2="192.0.2.1"), dict(portal="192.0.2.3"),
                    dict(target="bad"), dict(watchdog="/tmp/foo"), dict(data_device="/dev/sda"),
                    dict(sbd_device=self.data["data_device"]), dict(grafana_port=2224)]:
            with self.assertRaises(ValueError):
                san.settings(self.data | bad)

    def test_initial_active_only_and_fence_before_registration(self):
        with patch.object(san, "COROSYNC") as conf, patch.object(san, "command") as run, \
             patch.object(san, "online", return_value=False), patch.object(san.cluster, "prepare_sbd"), \
             patch.object(san.cluster, "stage") as stage:
            conf.exists.return_value = False
            run.return_value = "/2/040755/0/0/.//\n/2/040755/0/0/..//"
            with self.assertRaises(ValueError):
                san.bootstrap(self.standby, self.join, lambda: None, portal.save)
            run.assert_not_called()
            cfg = self.active | dict(phase="prepared")
            san.bootstrap(cfg, self.join, lambda: None, portal.save)
            self.assertEqual(cfg["phase"], "registered")
            self.assertEqual([c.args[1] for c in stage.call_args_list], [False, True])
            self.assertTrue(all(c.kwargs["appliance"] == san.signature(cfg) for c in stage.call_args_list))
            self.assertNotIn("beta", str(run.call_args_list))
            self.assertNotIn(self.join["password"], str([c.args for c in run.call_args_list]))

    def test_join_from_active_and_drill_recovery(self):
        ready = dict(local_owner=True, members=["alpha"], paired=False)
        with patch.object(san, "status", return_value=ready) as status, patch.object(san, "command") as run, \
             patch.object(san.cluster, "cluster_config"):
            with self.assertRaises(ValueError):
                san.operate(self.active, self.join | dict(signature="wrong"), None, lambda *_: None)
            run.assert_not_called()
            san.operate(self.active, self.join, None, lambda *_: None)
            self.assertEqual(run.call_args.args[:5], ("pcs", "cluster", "node", "add", "beta"))
            ready.update(paired=True)
            status.side_effect = [ready, dict(owner="")]
            with self.assertRaises(ValueError):
                san.operate(self.active, dict(step="test", confirmed=True), None, lambda *_: None)
            self.assertEqual(run.call_args.args[:4], ("pcs", "node", "unstandby", "alpha"))

    def test_cluster_ownership_requires_complete_managed_group_and_mount(self):
        xml = ('<crm_mon><summary><cluster_options stonith-enabled="true"/></summary>'
               '<nodes><node name="alpha" online="true"/><node name="beta" online="true"/></nodes>'
               '<resources><resource id="cxop-fence" role="Started"/><group>' +
               ''.join(f'<resource id="cxop-{name}" role="Started" managed="true"><node name="alpha"/></resource>'
                       for name in ("fs", "ip", "app")) + '</group></resources></crm_mon>')
        with patch.object(san, "online", return_value=True), patch.object(san, "command", return_value=xml) as cmd, \
             patch.object(san, "mounted", return_value=True) as mounted:
            self.assertTrue(san.status(self.active)["local_owner"])
            self.assertFalse(san.status(self.standby)["local_owner"])
            mounted.return_value = False
            self.assertFalse(san.status(self.active)["local_owner"])
            mounted.return_value = True
            for invalid in [xml.replace('managed="true"', 'managed="false"', 1),
                            xml.replace('stonith-enabled="true"', 'stonith-enabled="false"'),
                            xml.replace('name="alpha"/>', 'name="beta"/>', 1)]:
                cmd.return_value = invalid
                self.assertFalse(san.status(self.active)["local_owner"])

    def test_standby_cannot_write_or_start_outside_pacemaker(self):
        with patch.object(portal, "state", return_value=self.standby), \
             patch.object(san, "exclusive", return_value=ExitStack()), \
             patch.object(san, "status", return_value=dict(local_owner=False)), \
             patch.object(portal, "manage_workspace") as manage, patch.object(portal, "compose") as compose:
            for route in ("import", "test-workspace", "setup", "service-action", "restore", "handoff"):
                with self.assertRaises(ValueError):
                    portal.action("/api/"+route, {})
            with self.assertRaises(ValueError):
                portal.configure(self.standby)
            manage.assert_not_called()
            compose.assert_not_called()

    def test_agent_reuses_shared_state_and_rejects_wrong_filesystem(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(san, "MOUNT", Path(tmp)), \
             patch.object(san, "ROOT", Path(tmp)/"appliance"), patch.object(san, "mounted", return_value=True), \
             patch.object(san, "command", return_value="shared"):
            with self.assertRaises(ValueError):
                agent.initialize(self.standby)
            agent.initialize(self.active)
            manifest = san.ROOT/"workspace.json"
            manifest.write_text("[]")
            agent.initialize(self.standby)
            self.assertEqual(manifest.read_text(), "[]")
            with self.assertRaises(ValueError):
                agent.initialize(self.standby | dict(days=30))

    def test_monitor_requires_database_and_complete_stack(self):
        names = ["grafana", "storage1", "gateway", "loki", "collector"]
        with patch.dict(portal.os.environ, OCF_RESKEY_profile=san.signature(self.active)), \
             patch.object(san, "mounted", return_value=True), patch.object(portal, "STACK"), \
             patch.object(portal.operations, "service_names", return_value=names+["init"]), \
             patch.object(agent, "containers") as rows:
            rows.return_value = []
            self.assertEqual(agent.monitor(self.active), 7)
            rows.return_value = [(name, "Up 3 minutes") for name in names]
            self.assertEqual(agent.monitor(self.active), 0)
            rows.return_value.pop(1)
            self.assertEqual(agent.monitor(self.active), 1)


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
