"""Fast persistent HTTP JSON-RPC control client for desktop-capable sandbox VMs.

Pairs with mcp-virtual-computer's persistent `/control` endpoint on port 6080
(batch micro-actions, WebP/JPEG frames, visual-stability settle, zero per-click exec)
while remaining dependency-free and compatible with Docker, Fly, Modal, and E2B sandboxes.
"""

from __future__ import annotations

import asyncio
import http.client
import json
import ssl
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from kilntainers.backends.base import ExecRequest, Sandbox


class FastControlError(Exception):
    """Raised when a fast control command fails."""


def control_http_url_from_desktop_url(desktop_url: str) -> str:
    """Map ws(s)://host[:port][/token]/websockify -> http(s)://host[:port][/token]/control."""
    parts = urlsplit(desktop_url)
    scheme = "https" if parts.scheme in {"wss", "https"} else "http"
    path = parts.path.rstrip("/")
    if path.endswith("/websockify"):
        new_path = path[: -len("/websockify")] + "/control"
    else:
        new_path = (path + "/control") if path else "/control"
    return urlunsplit((scheme, parts.netloc, new_path, "", ""))


def _http_post_json(
    url: str, payload: dict[str, Any], timeout: float
) -> dict[str, Any]:
    parts = urlsplit(url)
    host = parts.hostname or "127.0.0.1"
    is_tls = parts.scheme == "https"
    port = parts.port or (443 if is_tls else 80)
    path = parts.path or "/control"
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    conn: http.client.HTTPConnection
    if is_tls:
        conn = http.client.HTTPSConnection(
            host, port, timeout=timeout, context=ssl.create_default_context()
        )
    else:
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.request(
            "POST",
            path,
            body=body,
            headers={
                "Content-Type": "application/json",
                "Content-Length": str(len(body)),
                "Connection": "close",
            },
        )
        res = conn.getresponse()
        raw = res.read()
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise FastControlError("Control endpoint returned non-object JSON.")
        if res.status >= 400 or data.get("error"):
            raise FastControlError(str(data.get("error") or f"HTTP {res.status}"))
        return data
    finally:
        conn.close()


class FastControlClient:
    """Async persistent-control caller with automatic fallback to sandbox.exec."""

    def __init__(self, control_url: str, *, timeout: float = 30.0) -> None:
        self.control_url = control_url
        self.timeout = timeout

    @classmethod
    def from_desktop_url(
        cls, desktop_url: str, *, timeout: float = 30.0
    ) -> FastControlClient:
        return cls(control_http_url_from_desktop_url(desktop_url), timeout=timeout)

    async def call(
        self,
        action: str,
        payload: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        body = {"action": action, **(payload or {})}
        return await asyncio.to_thread(
            _http_post_json, self.control_url, body, float(timeout or self.timeout)
        )

    async def batch(
        self,
        steps: list[dict[str, Any]],
        *,
        step_delay_ms: int = 25,
        settle: bool | dict[str, Any] | None = None,
        timeout: float = 45.0,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"steps": steps, "step_delay_ms": step_delay_ms}
        if settle is not None:
            payload["settle"] = settle
        return await self.call("batch", payload, timeout=timeout)


async def fast_desktop_action(
    sandbox: Sandbox,
    action: str,
    payload: dict[str, Any] | None = None,
    *,
    client: FastControlClient | None = None,
    working_directory: str = "/workspace",
    timeout: int = 30,
    output_limit: int = 2 * 1024 * 1024,
) -> dict[str, Any]:
    """Execute one desktop action via persistent /control when provided, falling back to exec."""
    if client is not None:
        try:
            return await client.call(action, payload, timeout=float(timeout))
        except FastControlError:
            raise
        except Exception:
            pass
    request_payload = {"action": action, **(payload or {})}
    result = await sandbox.exec(
        ExecRequest(
            args=["python3", "/usr/local/bin/desktop-control"],
            stdin=json.dumps(request_payload),
            working_directory=working_directory,
            timeout=timeout,
            output_limit=output_limit,
        )
    )
    if result.exit_code != 0:
        raise FastControlError(
            (result.stderr or result.stdout).strip() or f"Action '{action}' failed."
        )
    parsed = json.loads(result.stdout)
    if not isinstance(parsed, dict) or parsed.get("error"):
        raise FastControlError(
            str(parsed.get("error") if isinstance(parsed, dict) else "Invalid JSON")
        )
    return parsed
