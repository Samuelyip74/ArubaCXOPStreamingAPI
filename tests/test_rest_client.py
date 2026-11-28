import hashlib
import inspect
import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

from cxop.central_gets import CentralReads
from cxop.rest import EndpointCatalog, RestClient, RestError


class CatalogTests(unittest.TestCase):
    def test_indexes_all_gateway_verbs_and_encodes_path_values(self):
        verbs = ("get", "post", "put", "patch", "delete")
        document = {"openapi": "3.0.3", "paths": {"/things/{thing-id}": {"$ref": "#/components/pathItems/test"}},
                    "components": {"pathItems": {"test": {verb: {"operationId": verb} for verb in verbs}}}}
        operations = EndpointCatalog(document).operations
        self.assertEqual(set(operations), set(verbs))
        for verb, endpoint in operations.items():
            self.assertEqual(endpoint.method, verb.upper())
            self.assertEqual(endpoint.bind({"thing-id": "a/b c"}), "/things/a%2Fb%20c")
            with self.assertRaises(ValueError):
                endpoint.bind({})

    def test_fallback_keys_and_ambiguous_catalog(self):
        spec = {"swagger": "2.0", "paths": {"/a": {"get": {}}, "/b": {"get": {}}}}
        self.assertEqual(set(EndpointCatalog(spec).operations), {"GET /a", "GET /b"})
        for item in spec["paths"].values():
            item["get"]["operationId"] = "duplicate"
        with self.assertRaises(ValueError):
            EndpointCatalog(spec)


class TransportTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.credential = Mock()
        self.credential.get = AsyncMock(return_value="demo")
        self.client = RestClient("https://cxop.example.invalid/prefix/", self.credential)
        self.connection = self.enterContext(patch("cxop.rest.http.client.HTTPSConnection")).return_value
        self.reply = self.connection.getresponse.return_value
        self.reply.status = 200
        self.reply.getheaders.return_value = []
        self.reply.read.return_value = b'{"items":[]}'

    async def test_discovery_uses_encoded_cursor_and_gateway_prefix(self):
        self.assertEqual(await self.client.ap_page("token/+"), {"items": []})
        method, target = self.connection.request.call_args.args
        self.assertEqual(method, "GET")
        self.assertEqual(target, "/prefix/network-monitoring/v1/aps?limit=1000&sort=serialNumber&next=token%2F%2B")
        self.connection.close.assert_called_once()

    async def test_all_named_reads_match_published_operation_contracts(self):
        # Fingerprint computed independently from HPE's 26.09 section index and OpenAPI operations.
        contracts = []
        for name, method in inspect.getmembers(CentralReads, inspect.iscoroutinefunction):
            if name.startswith("_"):
                continue
            params = list(inspect.signature(method).parameters.values())[1:]
            with self.subTest(method=name):
                # Unique values identify which Python parameter was sent to each wire field.
                values = {p.name: i if p.annotation in (int, int | None) else p.name
                          for i, p in enumerate(params)}
                with patch.object(self.client, "_get_json", new_callable=AsyncMock) as read:
                    await getattr(self.client, name)(**values)
                (path,), bindings = read.await_args
                fields = []
                for location in ("path", "query"):
                    for wire_name, value in bindings.get(location + "_params", {}).items():
                        p, = [p for p in params if values[p.name] == value]
                        fields.append((location, wire_name, p.name, "integer" if type(value) is int else "string",
                                       p.default is inspect.Parameter.empty))
                self.assertEqual(len(fields), len(params))
                contracts.append([name, path, sorted(fields)])
        self.assertEqual(len(contracts), 62)
        encoded = json.dumps(sorted(contracts), separators=(",", ":")).encode()
        self.assertEqual(hashlib.sha256(encoded).hexdigest(),
                         "367825eae4df279ddcf478adaeb69379ba18dee7b69e3db1597126ed1c53afc4")

    async def test_named_get_encodes_path_and_query_and_returns_full_json(self):
        data = await self.client.get_access_point_wlan_throughput_v1(
            serial_number="demo", wlan_name="guest/staff", site_name="School A+B")
        self.assertEqual(data, {"items": []})
        self.assertEqual(self.connection.request.call_args.args, (
            "GET", "/prefix/network-monitoring/v1/aps/demo/wlans/guest%2Fstaff/throughput-trends"
                   "?site-name=School+A%2BB"))

    async def test_required_application_query_arguments(self):
        with self.assertRaises(TypeError):
            await self.client.list_applications_v1(site_id="1")
        self.credential.get.assert_not_awaited()

    async def test_binary_upload_and_empty_response(self):
        self.reply.status = 204
        self.reply.read.return_value = b""
        result = await self.client.request("PUT", "/example/image", body=b"abc",
                                           headers={"Content-Type": "image/png"})
        self.assertEqual((result.status, result.body), (204, b""))
        self.assertEqual(self.connection.request.call_args.kwargs["body"], b"abc")

    async def test_unauthorized_write_is_not_replayed(self):
        self.reply.status = 401
        with self.assertRaises(RestError) as error:
            await self.client.request("POST", "/example")
        self.assertEqual(error.exception.status, 401)
        self.credential.rejected.assert_called_once_with("demo")
        self.connection.request.assert_called_once()
        self.reply.read.assert_not_called()

    async def test_rejects_origin_or_header_override_and_oversize_response(self):
        for path in ("https://other.invalid/", "//other.invalid", "/prefix/%2e%2e/test"):
            with self.assertRaises(ValueError):
                await self.client.request("GET", path)
        with self.assertRaises(ValueError):
            await self.client.request("GET", "/", headers={"HOST": "other.invalid"})
        self.credential.get.assert_not_awaited()
        self.client.limit = 2
        with self.assertRaises(ValueError):
            await self.client.request("GET", "/")
        self.reply.read.assert_called_once_with(3)
