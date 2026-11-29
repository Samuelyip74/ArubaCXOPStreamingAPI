"""Connection settings for a single workspace collector."""
from pathlib import Path

from .auth import secret_file
from .config import secure_url, stream_base_url, workspace_id


def endpoint(value: str) -> str:
    secure_url(value, "https")
    if not value.isascii() or any(c.isspace() or c in "$\\" for c in value):
        raise ValueError("invalid workspace endpoint")
    return value


def workspace_environment(source: dict) -> dict[str, str]:
    if set(source) - {"id", "inventory_url", "token_endpoint", "client_auth", "stream_enabled",
                      "private_ca", "stream_base_url", "client_id_file", "client_secret_file", "simulation",
                      "rest_metrics", "rest_poll_seconds", "syslog_udp_port", "syslog_tls_port"}:
        raise ValueError("unknown workspace setting")
    scope = workspace_id(source["id"])
    stream = source.get("stream_enabled", False)
    private_ca = source.get("private_ca", False)
    method = source.get("client_auth", "client_secret_post")
    if type(stream) != bool or type(private_ca) != bool or method not in {"client_secret_post", "client_secret_basic"}:
        raise ValueError("invalid workspace settings")
    for setting in ("syslog_udp_port", "syslog_tls_port"):
        if setting in source:
            port = source[setting]
            if type(port) != int or not 1 <= port <= 65535:
                raise ValueError(f"{setting} must be a port in 1..65535")
    token = source.get("token_endpoint")
    sources = source.get("rest_metrics", [])
    seconds = source.get("rest_poll_seconds", 300)
    if (not isinstance(sources, list) or any(s not in ("aps", "radios", "clients", "throughput", "ethernet") for s in sources)
            or len(sources) != len(set(sources)) or type(seconds) != int or not 15 <= seconds <= 86400):
        raise ValueError("invalid REST measurement settings")
    if sources and not source["inventory_url"].endswith("/network-monitoring/v1/aps"):
        raise ValueError("invalid REST measurement base")
    if not token and ("client_id_file" in source or "client_secret_file" in source):
        raise ValueError("OAuth credential files require token_endpoint")
    return {
        "CXOP_WORKSPACE": scope,
        "CXOP_REST_METRICS": ",".join(sources),
        "CXOP_REST_POLL_SECONDS": str(seconds),
        "CXOP_INVENTORY_URL": endpoint(source["inventory_url"]),
        "CXOP_INVENTORY_TOKEN_ENDPOINT": endpoint(token) if token else "",
        "CXOP_INVENTORY_TOKEN_FILE": "" if token else "inventory-token",
        "CXOP_INVENTORY_CLIENT_AUTH": method,
        "CXOP_STREAM_BASE_URL": stream_base_url(source["stream_base_url"]) if "stream_base_url" in source else "",
        "CXOP_CLIENT_ID_FILE": secret_file(Path("."), source.get("client_id_file", "client-id")).name,
        "CXOP_CLIENT_SECRET_FILE": secret_file(Path("."), source.get("client_secret_file", "client-secret")).name,
        "CXOP_STREAM_ENABLED": str(stream).lower(),
        "CXOP_CA": "/config/ca.crt" if private_ca else "",
    }
