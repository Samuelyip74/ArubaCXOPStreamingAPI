"""Local TLS OAuth client-credentials issuer used by the simulator."""
import hashlib
import hmac
import json
import os
import secrets
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


class Tokens:
    def __init__(self):
        self.key = secrets.token_bytes(32)

    def signature(self, claims):
        return hmac.new(self.key, claims.encode(), hashlib.sha256).hexdigest()

    def issue(self):
        claims = f"{int(time.time()) + 7200}.{secrets.token_hex(12)}"
        return claims + "." + self.signature(claims)

    def valid(self, token):
        claims, _, mac = token.rpartition(".")
        expiry, _, nonce = claims.partition(".")
        return (len(token) < 256 and token.isascii() and expiry.isdecimal() and bool(nonce)
                and hmac.compare_digest(self.signature(claims), mac) and int(expiry) > time.time())


def issuer(tls, tokens):
    url = urlsplit(os.environ["CXOP_INVENTORY_TOKEN_ENDPOINT"])
    directory = Path("/config")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            if self.path != url.path:
                return self.send_error(404)
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 4096:
                    raise ValueError
                form = parse_qs(self.rfile.read(length).decode("ascii"), strict_parsing=True)
            except (ValueError, UnicodeError):
                return self.send_error(400)
            for field, setting in (("client_id", "CXOP_CLIENT_ID_FILE"), ("client_secret", "CXOP_CLIENT_SECRET_FILE")):
                expected = (directory / os.environ[setting]).read_bytes().strip()
                if not hmac.compare_digest(form.get(field, [""])[0].encode(), expected):
                    return self.send_error(401)
            if form.get("grant_type") != ["client_credentials"]:
                return self.send_error(400)
            body = json.dumps(dict(access_token=tokens.issue(), token_type="Bearer", expires_in=7200)).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = HTTPServer(("0.0.0.0", url.port or 443), Handler)
    server.socket = tls.wrap_socket(server.socket, server_side=True)
    return server
