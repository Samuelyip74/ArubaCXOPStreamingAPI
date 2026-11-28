"""Select the local simulated workspace before starting a demo component."""
import json
import os
import socket
import sys
from pathlib import Path
from urllib.parse import urlsplit

from cxop.workspace import workspace_environment


def main() -> None:
    sources = json.loads(Path("/demo-workspaces.json").read_text(encoding="utf-8-sig"))
    source, = [item for item in sources if item["id"] == "emulator" and "simulation" in item]
    env = workspace_environment(source)
    for key in ("CXOP_INVENTORY_URL", "CXOP_STREAM_BASE_URL", "CXOP_INVENTORY_TOKEN_ENDPOINT"):
        if urlsplit(env[key]).hostname != "emulator":
            raise ValueError("demo endpoints must use the internal emulator hostname")
    api_port = urlsplit(env["CXOP_STREAM_BASE_URL"]).port or 443
    issuer_port = urlsplit(env["CXOP_INVENTORY_TOKEN_ENDPOINT"]).port or 443
    if ((urlsplit(env["CXOP_INVENTORY_URL"]).port or 443) != api_port or issuer_port == api_port
            or env["CXOP_INVENTORY_CLIENT_AUTH"] != "client_secret_post"):
        raise ValueError("demo REST and WSS share a port; the client_secret_post issuer needs its own port")
    if sys.argv[1:] == ["--health"]:
        for port in (api_port, issuer_port):
            with socket.create_connection(("127.0.0.1", port), timeout=2):
                pass
        return
    simulation = source["simulation"]
    if set(simulation) != {"aps", "schools", "frames_per_second"}:
        raise ValueError("invalid simulation settings")
    os.environ.update(env, DEMO_APS=str(simulation["aps"]), DEMO_SCHOOLS=str(simulation["schools"]),
                      DEMO_FRAMES_PER_SECOND=str(simulation["frames_per_second"]))
    os.execvp(sys.argv[1], sys.argv[1:])


if __name__ == "__main__":
    main()
