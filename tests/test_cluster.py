"""Ownership and failure behaviour of the Pacemaker deployment."""
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools.workspaces import render, write_overlay
from tools.convert_outbox import convert
from cxop.config import targets
from cxop.outbox import Outbox
from deploy import shared

loader = importlib.machinery.SourceFileLoader("cxop_cluster_agent", str(Path(__file__).resolve().parents[1]/"deploy/ha/stack"))
spec = importlib.util.spec_from_loader(loader.name, loader)
agent = importlib.util.module_from_spec(spec)
loader.exec_module(agent)


class ClusterTests(unittest.TestCase):
    volumes = {name: f"00000000-0000-4000-8000-00000000000{i}" for i, name in enumerate(shared.ROOTS)}

    def shared_overlay(self, **extra):
        files = render(self.sources, "vip.example.invalid", {"volumes": self.volumes, **extra})
        self.overlay.write_text(files["compose.json"])
        return files

    def test_shared_owner_and_budget(self):
        files = self.shared_overlay(queue_weights={"local": 3, "east": 1})
        specs = json.loads(files["compose.json"])["services"]
        self.assertEqual(agent.expected(), {"grafana", "gateway", "collector", "collector-east"})
        with patch.object(agent, "COMPONENT", "database"):
            self.assertEqual(agent.expected(), {"storage"})
        for key, cap in (("collector", 750000000000), ("collector-east", 250000000000)):
            env = specs[key]["environment"]
            self.assertEqual(int(env["OUTBOX_BYTES"]), cap)
            with patch.dict(os.environ, env, clear=True):
                self.assertEqual(targets(), {"shared": "https://vip.example.invalid:8443/api/v1/import/prometheus"})
            self.assertTrue(specs[key]["volumes"][1]["source"].startswith("/srv/cxop-queue/"))
        self.assertNotIn("VM2_HOST", files["scrape.yml"] + files["haproxy.cfg"])
        self.assertIn("default_backend local_storage", files["haproxy.cfg"])
        self.assertIn("cxop_outbox_total_bytes", files["pipeline.yaml"])
        self.assertIn("cxop_oldest_seconds >= bool 3600", files["pipeline.yaml"])
        self.assertEqual(specs["storage"]["restart"], "no")
        self.assertFalse(specs["storage"]["volumes"][-1]["bind"]["create_host_path"])
        self.assertTrue(specs["backup"]["volumes"][0]["read_only"])

    def test_invalid_shared_configurations(self):
        for weights in ({"local": 1}, {"local": 0, "east": 1}, {"local": True, "east": 1}):
            with self.assertRaises(ValueError):
                self.shared_overlay(queue_weights=weights)
        with self.assertRaises(ValueError):
            render(self.sources, shared={"volumes": self.volumes})
        with self.assertRaises(ValueError):
            shared.validate_volumes(dict(self.volumes, queue=self.volumes["database"]))

    def test_workspace_update_cannot_silently_remove_shared_mode(self):
        path = self.overlay.parent / "storage.json"
        path.write_text(json.dumps({"volumes": self.volumes}))
        write_overlay(self.overlay.parent, self.sources, "vip.example.invalid", path)
        before = self.overlay.read_bytes()
        path.write_text("null")
        for supplied in (None, path):
            with self.assertRaises(ValueError):
                write_overlay(self.overlay.parent, self.sources, "vip.example.invalid", supplied)
            self.assertEqual(self.overlay.read_bytes(), before)

    def test_storage_restart_independent_of_application(self):
        self.shared_overlay()
        with patch.object(agent, "require_mounts") as mounts, patch.object(agent, "docker") as docker, \
                patch.object(agent, "monitor", return_value=0), patch.object(agent, "OWNER", self.overlay.parent / "ready"):
            agent.main("start")
            mounts.assert_called_once_with(self.volumes, ("state", "queue"))
            self.assertNotIn("storage", docker.call_args.args)
            with patch.object(agent, "COMPONENT", "database"):
                agent.main("start")
                self.assertEqual(docker.call_args.args[-1], "storage")
                self.assertNotIn("collector", docker.call_args.args)
                self.assertTrue(agent.OWNER.exists())
                mounts.assert_called_with(self.volumes, ("state", "queue", "database"))
                with patch.object(agent.subprocess, "run"), patch.object(agent, "running", return_value=[]):
                    docker.return_value = ""
                    self.assertEqual(agent.main("stop"), 0)
                    self.assertFalse(agent.OWNER.exists())

    def test_wrong_device_fails_closed(self):
        self.shared_overlay()
        with patch.object(Path, "is_mount", return_value=True), patch.object(Path, "is_block_device", return_value=False), \
                patch.object(agent, "docker") as docker, self.assertRaises(ValueError):
            agent.main("start")
        docker.assert_not_called()

    def test_drained_conversion_and_one_ack(self):
        src, dst = self.overlay.parent / "old", self.overlay.parent / "new"
        db = Outbox(src, 2**23, 0)
        db.put_many([(b"a", 1)], aliases=("inventory",))
        db.ack("vm1", 1, 1)
        db.close()
        with self.assertRaises(ValueError):
            convert(src, dst)
        self.assertFalse(dst.exists())
        db = Outbox(src, 2**23, 0)
        db.ack("vm2", 1, 1)
        db.close()
        convert(src, dst)
        with self.assertRaises(FileExistsError):
            convert(src, dst)
        db = Outbox(dst, 10**12, 0, ("shared",))
        self.assertIn("inventory", db.discovered_aliases())
        db.put(b"queued", 5)
        db.close()
        db = Outbox(dst, 10**12, 0, ("shared",))
        last, data, count = db.batch("shared")
        self.assertEqual((data, count), (b"queued", 5))
        db.ack("shared", last, count)
        self.assertEqual(db.stats(), [("shared", 0, 0)])
        self.assertIsNone(db.db.execute("select * from frames").fetchone())
        db.close()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.sources = [{"id": ws, "inventory_url": "https://example.invalid/aps"} for ws in ("local", "east")]
        self.files = render(self.sources, "telemetry.example.invalid")
        self.overlay = root / agent.OVERLAY
        self.overlay.parent.mkdir()
        self.overlay.write_text(self.files["compose.json"])
        self.enterContext(patch.object(agent, "ROOT", root))

    def test_overlay_owns_all_stateful_services(self):
        names = agent.expected()
        self.assertEqual(names, {"collector", "collector-east", "grafana"})
        services = json.loads(self.files["compose.json"])["services"]
        for name in names:
            mount, = [v for v in services[name]["volumes"] if isinstance(v,dict)]
            self.assertFalse(mount["bind"]["create_host_path"])
            self.assertTrue(mount["source"].startswith("/srv/cxop-ha/"))
        self.assertIn("telemetry.example.invalid:8443", self.files["scrape.yml"])
        self.assertIn("%{VM2_HOST}:8443", self.files["scrape.yml"])
        self.overlay.write_text(render(self.sources)["compose.json"])
        with self.assertRaises(ValueError):
            agent.expected()

    def test_start_without_mount_refused(self):
        with patch.object(agent, "docker") as docker, patch.object(Path,"is_mount",return_value=False):
            with self.assertRaises(ValueError):
                agent.main("start")
            docker.assert_not_called()

    def test_monitor_distinguishes_absent_partial_healthy(self):
        with patch.object(agent, "running", return_value=[]):
            self.assertEqual(agent.monitor(), 7)
        with patch.object(agent,"running",return_value=["a","b","c"]), patch.object(Path,"is_mount",return_value=True):
            for result, expected in [("collector running healthy",1),
                ("collector running healthy\ncollector-east running healthy\ngrafana running unhealthy",1),
                ("collector running healthy\ncollector-east running healthy\ngrafana running healthy",0)]:
                with patch.object(agent,"docker",return_value=result):
                    self.assertEqual(agent.monitor(),expected)

    def test_stop_checks_for_survivors(self):
        with patch.object(agent,"running",side_effect=[["a"],["a"]]), patch.object(agent,"docker") as docker:
            self.assertEqual(agent.main("stop"),1)
            docker.assert_called_once_with("stop","--time","40","a")
