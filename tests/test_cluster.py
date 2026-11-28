"""Ownership and failure behaviour of the Pacemaker deployment."""
import importlib.machinery
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools.workspaces import render

loader = importlib.machinery.SourceFileLoader("cxop_cluster_agent", str(Path(__file__).resolve().parents[1]/"deploy/ha/stack"))
spec = importlib.util.spec_from_loader(loader.name, loader)
agent = importlib.util.module_from_spec(spec)
loader.exec_module(agent)


class ClusterTests(unittest.TestCase):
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
