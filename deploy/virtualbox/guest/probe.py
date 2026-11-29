"""Execute in the collector image using its own authentication and TLS implementation."""
import asyncio
import json
import os
import sys
from pathlib import Path

from cxop.auth import inventory_credential
from cxop.config import capture
from cxop.inventory import inventory_client

os.environ.update(json.load(sys.stdin))
directory = Path("/config")
credential = inventory_credential(directory)
if os.environ["CXOP_STREAM_ENABLED"] == "true":
    capture(directory, credential)
if sys.argv[1] == "inventory":
    client, path = inventory_client(os.environ["CXOP_INVENTORY_URL"], credential)
    page = asyncio.run(client.ap_page(path=path, limit=1))
    if not isinstance(page.get("items"), list):
        raise ValueError("Invalid inventory response")
print(json.dumps({"ok": True}))
