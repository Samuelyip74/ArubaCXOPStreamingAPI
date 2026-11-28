"""Bearer credential providers. Secrets and OAuth responses stay out of exception logs."""
import asyncio
import base64
import http.client
import json
import os
import re
import ssl
import time
from collections.abc import Callable
from pathlib import Path
from typing import Protocol
from urllib.parse import quote_plus, urlencode, urlsplit


class Credential(Protocol):
    async def get(self) -> str: ...
    def rejected(self, value: str) -> None: ...


def opaque(value: str) -> str:
    if not value or len(value) > 16384 or any(ord(c) < 33 or ord(c) > 126 for c in value):
        raise ValueError("invalid credential")
    return value


def secret_file(directory: Path, filename: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", filename):
        raise ValueError("credential filename")
    return directory / filename


def read_token(path: Path) -> str:
    with path.open() as handle:
        raw = handle.read(16386)
    if len(raw) >= 16386:
        raise ValueError("oversize credential")
    return opaque(raw.strip())


class TokenFile:
    def __init__(self, path: Path):
        self.path = path

    async def get(self) -> str:
        return read_token(self.path)

    def rejected(self, value: str) -> None:
        # The external issuer owns renewal. The next handshake rereads the file.
        pass


def inventory_credential(directory: Path, shared: Credential | None = None) -> Credential:
    issuer = os.getenv("CXOP_INVENTORY_TOKEN_ENDPOINT")
    if issuer:
        return credentials({
            "mode": "client_credentials",
            "token_endpoint": issuer,
            "client_auth": os.getenv("CXOP_INVENTORY_CLIENT_AUTH", "client_secret_post"),
            "client_id_file": os.getenv("CXOP_CLIENT_ID_FILE", "client-id"),
            "client_secret_file": os.getenv("CXOP_CLIENT_SECRET_FILE", "client-secret"),
        }, directory, os.getenv("CXOP_CA") or None)
    filename = os.getenv("CXOP_INVENTORY_TOKEN_FILE")
    if filename:
        return TokenFile(secret_file(directory, filename))
    return shared if shared is not None else TokenFile(directory / "token")


class OAuth:
    def __init__(self, exchange: Callable[[], tuple[str, int]]):
        self.exchange = exchange
        self.lock = asyncio.Lock()
        self.refresh = self.expires = 0.0
        self.value = ""

    async def get(self) -> str:
        async with self.lock:
            now = time.monotonic()
            if now >= self.refresh:
                try:
                    value, ttl = await asyncio.to_thread(self.exchange)
                except Exception:
                    if now + 5 >= self.expires:
                        raise
                    self.refresh = now + 5
                else:
                    self.value = value
                    self.expires = now + ttl
                    self.refresh = self.expires - min(120, ttl / 4)
            return self.value

    def rejected(self, value: str) -> None:
        if value == self.value:
            self.refresh = self.expires = 0


def credentials(config: dict, directory: Path, ca: str | None) -> Credential:
    if config["mode"] == "access_token_file":
        return TokenFile(secret_file(directory, config["access_token_file"]))
    if config["mode"] != "client_credentials":
        raise ValueError("credential mode")
    from .config import secure_url
    issuer = urlsplit(secure_url(config["token_endpoint"], "https"))
    client = secret_file(directory, config["client_id_file"])
    secret = secret_file(directory, config["client_secret_file"])
    method = config["client_auth"]
    if method not in ("client_secret_basic", "client_secret_post"):
        raise ValueError("client authentication")
    tls = ssl.create_default_context(cafile=ca)

    def exchange() -> tuple[str, int]:
        fields = {"grant_type": "client_credentials"}
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        identity, password = read_token(client), read_token(secret)
        if method == "client_secret_post":
            fields.update(client_id=identity, client_secret=password)
        else:
            pair = f"{quote_plus(identity)}:{quote_plus(password)}".encode()
            headers["Authorization"] = "Basic " + base64.b64encode(pair).decode()
        if config.get("scope"):
            fields["scope"] = config["scope"]
        conn = http.client.HTTPSConnection(issuer.hostname, issuer.port, context=tls, timeout=10)
        try:
            conn.request("POST", issuer.path or "/", urlencode(fields), headers)
            response = conn.getresponse()
            if response.status != 200:
                raise OSError("credential exchange failed")
            raw = response.read(65537)
            if len(raw) > 65536:
                raise ValueError("credential response size")
            data = json.loads(raw)
            ttl = int(data["expires_in"])
            if ttl <= 0 or data["token_type"].lower() != "bearer":
                raise ValueError("credential response")
            return opaque(data["access_token"]), ttl
        finally:
            conn.close()

    return OAuth(exchange)
