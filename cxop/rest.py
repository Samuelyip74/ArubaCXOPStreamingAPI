"""Async REST client for the CX-OP API gateway. Paths are relative to the gateway prefix."""
import asyncio
import http.client
import json
import re
import ssl
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass
from urllib.parse import quote, unquote, urlencode, urlsplit

from .auth import Credential
from .central_gets import CentralReads, JsonValue
from .config import secure_url

METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
AP_LIST = "/network-monitoring/v1/aps"
PARAMETER = re.compile(r"\{([^{}\/]+)\}")


class RestError(Exception):
    def __init__(self, status: int):
        self.status = status
        super().__init__(f"CX-OP REST request returned HTTP {status}")


@dataclass(frozen=True)
class Response:
    status: int
    headers: Mapping[str, str]
    body: bytes

    def json(self):
        return json.loads(self.body)


def validate_path(path: str) -> None:
    decoded = unquote(path)
    if (not path.startswith("/") or path.startswith("//") or "?" in path or "#" in path
            or "\\" in decoded or any(s in (".", "..") for s in decoded.split("/"))
            or not decoded.isprintable() or not path.isascii() or " " in path):
        raise ValueError("expected an encoded gateway-relative path")


@dataclass(frozen=True)
class Endpoint:
    method: str
    path: str

    def bind(self, parameters: Mapping[str, str]) -> str:
        if set(parameters) != set(PARAMETER.findall(self.path)):
            raise ValueError("path parameter mismatch")
        path = PARAMETER.sub(lambda m: quote(parameters[m[1]], safe=""), self.path)
        validate_path(path)
        return path


class EndpointCatalog:
    """Index a bundled OpenAPI 3 or Swagger 2 document without contacting any server."""

    def __init__(self, document: dict):
        if not (str(document.get("openapi", "")).startswith("3.") or document.get("swagger") == "2.0"):
            raise ValueError("expected OpenAPI 3 or Swagger 2")
        self.operations: dict[str, Endpoint] = {}
        for path, item in document["paths"].items():
            if path.startswith("x-"):
                continue
            validate_path(path)
            visited = set()
            while "$ref" in item:
                ref = item["$ref"]
                if not ref.startswith("#/") or ref in visited or len(item) != 1:
                    raise ValueError("provide a bundled, unambiguous path-item reference")
                visited.add(ref)
                item = document
                for part in unquote(ref[2:]).split("/"):
                    item = item[part.replace("~1", "/").replace("~0", "~")]
            for verb, operation in item.items():
                if verb.upper() not in METHODS:
                    continue
                endpoint = Endpoint(verb.upper(), path)
                key = operation.get("operationId") or f"{endpoint.method} {path}"
                if key in self.operations:
                    raise ValueError("duplicate operation identifier")
                self.operations[key] = endpoint


class RestClient(CentralReads):
    def __init__(self, base_url: str, credential: Credential, *, ca_file: str | None = None,
                 timeout: float = 20, max_response_bytes: int = 16 << 20):
        self.base = urlsplit(secure_url(base_url, "https"))
        if self.base.path:
            validate_path(self.base.path)
        if timeout <= 0 or max_response_bytes <= 0:
            raise ValueError("invalid REST limits")
        self.tls = ssl.create_default_context(cafile=ca_file)
        self.credential = credential
        self.timeout = timeout
        self.limit = max_response_bytes
        self._pacing = asyncio.Lock()
        self._next_request = 0.0

    async def _get_json(self, path: str, *, path_params: Mapping[str, str] | None = None,
                        query_params: Mapping[str, str | int | None] | None = None) -> JsonValue:
        bound = Endpoint("GET", path).bind(path_params or {})
        query = {k: v for k, v in (query_params or {}).items() if v is not None}
        response = await self.request("GET", bound, query=query, headers={"Accept": "application/json"})
        return response.json() if response.body else None

    async def request(self, method: str, path: str, *, query: Mapping | None = None,
                      body: bytes | None = None, headers: Mapping[str, str] | None = None) -> Response:
        validate_path(path)
        method = method.upper()
        if method not in METHODS:
            raise ValueError("unsupported HTTP method")
        target = self.base.path.rstrip("/") + path
        if query:
            target += "?" + urlencode(query, doseq=True)
        extra = dict(headers or {})
        if any(k.lower() in {"authorization", "host", "content-length", "transfer-encoding",
                             "proxy-authorization"} for k in extra):
            raise ValueError("reserved request header")
        # The gateway's account-wide budget is shared. Pace this client to 8 requests/s.
        async with self._pacing:
            loop = asyncio.get_running_loop()
            await asyncio.sleep(max(0, self._next_request - loop.time()))
            self._next_request = loop.time() + 0.125
        token = await self.credential.get()
        try:
            return await asyncio.to_thread(self._send, method, target, body,
                                           {"Authorization": "Bearer " + token, **extra})
        except RestError as exc:
            if exc.status == 401:
                self.credential.rejected(token)
            raise

    def _send(self, method: str, target: str, body: bytes | None, headers: dict) -> Response:
        conn = http.client.HTTPSConnection(self.base.hostname, self.base.port, context=self.tls,
                                           timeout=self.timeout)
        try:
            conn.request(method, target, body=body, headers=headers)
            reply = conn.getresponse()
            if not 200 <= reply.status < 300:
                raise RestError(reply.status)
            data = reply.read(self.limit + 1)
            if len(data) > self.limit:
                raise ValueError("REST response exceeds configured limit")
            return Response(reply.status, dict(reply.getheaders()), data)
        finally:
            conn.close()

    async def ap_page(self, cursor: str = "", *, path: str = AP_LIST, limit: int = 1000) -> dict:
        if not 1 <= limit <= 1000:
            raise ValueError("AP list page size")
        query = {"limit": str(limit), "sort": "serialNumber"}
        if cursor:
            query["next"] = cursor
        response = await self.request("GET", path, query=query, headers={"Accept": "application/json"})
        if response.status != 200:
            raise RestError(response.status)
        return response.json()


async def cursor_items(fetch: Callable[[str], Awaitable[dict]], *, max_items: int) -> AsyncIterator[dict]:
    """Traverse HPE items/count/total/next collections, enforcing a complete snapshot."""
    cursors = set()
    cursor = ""
    total = None
    count = 0
    while True:
        page = await fetch(cursor)
        items = page["items"]
        if (not isinstance(items, list) or type(page["total"]) is not int
                or not 0 <= page["total"] <= max_items or type(page["count"]) is not int
                or page["count"] != len(items) or total is not None and total != page["total"]):
            raise ValueError("invalid page")
        total = page["total"]
        count += len(items)
        if count > total:
            raise ValueError("inconsistent inventory")
        for item in items:
            yield item
        cursor = page.get("next")
        if cursor in (None, "") and count == total:
            return
        if not isinstance(cursor, str) or not cursor or len(cursor) > 1024 or cursor in cursors or not items:
            raise ValueError("incomplete pagination")
        cursors.add(cursor)
