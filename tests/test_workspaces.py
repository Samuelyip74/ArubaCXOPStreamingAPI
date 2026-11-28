import json
import unittest
from pathlib import Path

from cxop.schema import Observation, sample_lines
from cxop.v3044 import stream
from tools.workspaces import render


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.source = {"id": "central-a", "inventory_url": "https://region.example/aps",
                       "token_endpoint": "https://issuer.example/token"}

    def test_same_region_independent_credentials_state_and_scrapes(self):
        output = render([self.source, dict(self.source, id="central-b")])
        services = json.loads(output["compose.json"])["services"]
        for name, scope in [("collector", "central-a"), ("collector-central-b", "central-b")]:
            collector = services[name]
            self.assertEqual(collector["environment"]["CXOP_WORKSPACE"], scope)
            self.assertIn("${SITE}/workspaces/" + scope + "/capture:/config:ro", collector["volumes"])
            self.assertIn("${DATA}/workspaces/" + scope + "/outbox:/data", collector["volumes"])
            self.assertIn("/collector-metrics/" + scope, output["haproxy.cfg"])
            self.assertIn('"workspace": "' + scope + '"', output["scrape.yml"])
        dashboard = json.loads(output["inventory.json"])
        self.assertIn('workspace="$workspace"', dashboard["templating"]["list"][1]["query"])
        self.assertIn('workspace="$workspace"', dashboard["panels"][0]["targets"][0]["expr"])

    def test_duplicate_or_unsafe_ids_and_embedded_credentials_rejected(self):
        for sources in ([self.source, self.source], [dict(self.source, id="../other")],
                        [dict(self.source, inventory_url="https://name:pass@example.invalid/aps")]):
            with self.assertRaises(ValueError):
                render(sources)

    def test_local_emulator_is_excluded_from_production(self):
        root = Path(__file__).resolve().parents[1]
        demo, = json.loads((root / "config/emulator/workspaces.json").read_text())
        services = json.loads(render([demo, self.source])["compose.json"])["services"]
        self.assertEqual(services["collector"]["environment"]["CXOP_WORKSPACE"], "central-a")
        self.assertNotIn("collector-emulator", services)

    def test_same_device_and_timestamp_from_two_workspaces(self):
        data = [Observation("ap_test", "serial", 1, 1700000000)]
        for scope in ("central-a", "central-b"):
            rows = sample_lines(data, {"ap_test": "s"}, {"serial": "ap1"}, 1700000000000,
                                workspace=scope)
            self.assertIn(f'ap="ap1",workspace="{scope}"', rows[0][1])

    def test_workspace_stream_uses_its_gateway_and_credential_references(self):
        source = dict(self.source, stream_base_url="wss://region.example/gateway/",
                      client_id_file="service-id", client_secret_file="service-secret")
        env = json.loads(render([source])["compose.json"])["services"]["collector"]["environment"]
        self.assertEqual(env["CXOP_CLIENT_ID_FILE"], "service-id")
        self.assertEqual(env["CXOP_CLIENT_SECRET_FILE"], "service-secret")
        spec = {"endpoint": "/network-monitoring/v1/test", "api_version": "v1",
                "event_types": ["test.event"]}
        base = env["CXOP_STREAM_BASE_URL"]
        self.assertEqual(stream("ap-monitoring", spec, base).connection("test")[0],
                         "wss://region.example/gateway/network-monitoring/v1/test?event-types=test.event")
        for path in ("//other.example/v1/test", "wss://other.example/v1/test", "/../v1/test",
                     "/v1/test?q=1", "/v1/test#fragment"):
            with self.assertRaises(ValueError):
                stream("ap-monitoring", dict(spec, endpoint=path), base)
        with self.assertRaises(ValueError):
            render([dict(source, client_secret_file="../other")])
