"""Tests for persistent fast control client in mcp-sandbox-computer-vm-for-ai."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest

from kilntainers.backends.base import ExecResult
from kilntainers.backends.test_utils import MockSandbox
from kilntainers.fast_control import (
    FastControlClient,
    FastControlError,
    control_http_url_from_desktop_url,
    fast_desktop_action,
)


def test_control_http_url_mapping() -> None:
    assert (
        control_http_url_from_desktop_url("wss://vm.internal:6080/tok/websockify")
        == "https://vm.internal:6080/tok/control"
    )
    assert (
        control_http_url_from_desktop_url("ws://127.0.0.1:6080/websockify")
        == "http://127.0.0.1:6080/control"
    )


async def test_fast_control_http_and_fallback() -> None:
    received: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            received.append(body)
            if body.get("action") == "fail":
                reply = json.dumps({"error": "bad action"}).encode("utf-8")
                self.send_response(400)
            else:
                reply = json.dumps({"ok": True, "echo": body["action"]}).encode("utf-8")
                self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        client = FastControlClient.from_desktop_url(
            f"ws://127.0.0.1:{port}/tok/websockify"
        )
        sandbox = MockSandbox()
        res = await fast_desktop_action(
            sandbox, "click", {"x": 10, "y": 20}, client=client
        )
        assert res == {"ok": True, "echo": "click"}
        assert len(sandbox.exec_calls) == 0

        batch = await client.batch(
            [{"action": "click", "x": 1, "y": 2}],
            settle={"format": "webp"},
        )
        assert batch["echo"] == "batch"
        assert received[-1]["settle"] == {"format": "webp"}

        with pytest.raises(FastControlError, match="bad action"):
            await client.call("fail")
    finally:
        server.shutdown()
        server.server_close()

    # Fallback to exec when HTTP endpoint is unreachable
    fallback_sandbox = MockSandbox(
        exec_results=[
            ExecResult(
                stdout=json.dumps({"ok": True, "via": "exec"}),
                stderr="",
                exit_code=0,
                exec_duration_ms=2,
            )
        ]
    )
    dead_client = FastControlClient(f"http://127.0.0.1:{port}/tok/control", timeout=1.0)
    fallback_res = await fast_desktop_action(
        fallback_sandbox, "ping", client=dead_client
    )
    assert fallback_res == {"ok": True, "via": "exec"}
    assert len(fallback_sandbox.exec_calls) == 1
