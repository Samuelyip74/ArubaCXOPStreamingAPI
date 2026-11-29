"""Shared validation of workspace endpoints, IDs and credential file references."""
import re
from pathlib import Path
from urllib.parse import urlsplit


def secure_url(value: str, scheme: str) -> str:
    parts = urlsplit(value)
    if (parts.scheme != scheme or not parts.hostname or parts.username is not None
            or parts.password is not None or parts.fragment or parts.query):
        raise ValueError("invalid endpoint")
    return value


def stream_base_url(value: str) -> str:
    secure_url(value, "wss")
    parsed = urlsplit(value)
    if (not re.fullmatch(r"[A-Za-z0-9.\-:\[\]]+", parsed.netloc)
            or value != value.strip() or not value.isascii()
            or any(c.isspace() or ord(c) < 32 for c in value)
            or "?" in value or "#" in value):
        raise ValueError("invalid stream base URL")
    if parsed.path.rstrip("/"):
        stream_path(parsed.path.rstrip("/"))
    return value.rstrip("/")


def stream_path(value: str) -> str:
    if (not re.fullmatch(r"(?:/[a-zA-Z0-9._~-]+)+", value)
            or any(part in {".", ".."} for part in value.split("/"))):
        raise ValueError("expected a stream endpoint path")
    return value


def workspace_id(value: str) -> str:
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,30}", value):
        raise ValueError("invalid workspace ID")
    return value


def secret_file(directory: Path, filename: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", filename):
        raise ValueError("credential filename")
    return directory / filename
