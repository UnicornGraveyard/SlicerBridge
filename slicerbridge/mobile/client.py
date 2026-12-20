"""Shared outbound-only client. Never forward an authorization header on redirects."""
from __future__ import annotations

import http.client
import json
from urllib.parse import urlsplit, urlencode

from .queue import Rejected


class Client:
    def __init__(self, origin, token):
        u = urlsplit(origin)
        if not u.hostname or u.username is not None or u.password is not None or u.query or u.fragment or u.path not in ("", "/"):
            raise ValueError("Expected a private HTTPS origin")
        if u.scheme == "http" and u.hostname in ("127.0.0.1", "::1"):
            self.connection = http.client.HTTPConnection
        elif u.scheme == "https":
            self.connection = http.client.HTTPSConnection
        else:
            raise ValueError("HTTPS required outside loopback")
        self.host, self.port, self.token = u.hostname, u.port, token

    def request(self, path, body=None, key=None):
        headers = {"Authorization": "Bearer " + self.token}
        if key:
            headers["Idempotency-Key"] = key
        if isinstance(body, dict):
            headers["Content-Type"] = "application/json"
            body = json.dumps(body).encode()
        conn = self.connection(self.host, self.port, timeout=15)
        try:
            conn.request("GET" if body is None else "POST", path, body=body, headers=headers)
            response = conn.getresponse()
            if response.status != 200:
                raise Rejected(f"Server returned HTTP {response.status}", response.status)
            return json.loads(response.read())
        finally:
            conn.close()

    def upload(self, model: bytes, kind: str, profile: str, key: str, printer="h2d"):
        query = urlencode(dict(format=kind, printer=printer, material="PLA", profile=profile))
        return self.request("/jobs?" + query, model, key)


def mobile_mcp(client):
    """Separate opt-in process. The normal stdio server stays offline."""
    import base64
    import re
    from mcp.types import ToolAnnotations
    try:
        from mcp.server.mcpserver import MCPServer
    except ImportError:
        from mcp.server.fastmcp import FastMCP as MCPServer
    from .model import MAX_MODEL

    server = MCPServer("slicerbridge-mobile")

    @server.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True,
                                             openWorldHint=True))
    def queue_model(model_base64: str, file_format: str, profile: str, idempotency_key: str, printer: str = "h2d") -> dict:
        """Upload STL or core 3MF bytes for h2d or h3c PLA review. Use standard or fit (+90 X), reuse key on retries."""
        if len(model_base64) > 4 * MAX_MODEL // 3 or not re.fullmatch(r"[\w-]{12,128}", idempotency_key, re.ASCII):
            raise ValueError("Check model size and key")
        result = client.upload(base64.b64decode(model_base64, validate=True), file_format, profile, idempotency_key, printer)
        return {"id": result["id"], "state": result["state"]}

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True,
                                             openWorldHint=True))
    def print_status(job_id: str) -> dict:
        """Check the queue and estimates. Approval is only available on the owner's phone."""
        if not re.fullmatch("[a-f0-9]{32}", job_id):
            raise ValueError("Invalid job ID")
        job = client.request("/jobs/" + job_id)
        job.get("review", {}).pop("preview", None)
        return job

    return server
