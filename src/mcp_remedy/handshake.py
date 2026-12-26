"""Live MCP protocol handshake probe for stdio and HTTP/SSE servers."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from typing import Any

from . import __version__
from .models import HandshakeResult, ServerSpec, ToolSchema
from .tokens import parse_tool_schemas

MCP_PROTOCOL_VERSION = "2024-11-05"


def _terminate_process(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=1.5)
    except Exception:
        try:
            proc.kill()
            proc.wait(timeout=1.5)
        except Exception:
            pass


def _reader_thread(
    stream: Any, out_queue: queue.Queue[bytes | None]
) -> None:
    try:
        while True:
            line = stream.readline()
            if not line:
                break
            out_queue.put(line)
    except Exception:
        pass
    finally:
        out_queue.put(None)


def _read_jsonrpc_response(
    stdout_q: queue.Queue[bytes | None],
    expected_id: int,
    deadline: float,
) -> tuple[dict[str, Any] | None, list[str]]:
    """Read newline-delimited JSON-RPC messages until `expected_id` arrives."""
    noise: list[str] = []
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None, noise
        try:
            raw = stdout_q.get(timeout=min(remaining, 0.2))
        except queue.Empty:
            continue
        if raw is None:
            return None, noise

        line = raw.decode("utf-8", errors="replace").strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            noise.append(line)
            continue

        if isinstance(msg, dict) and msg.get("id") == expected_id:
            return msg, noise


def probe_stdio_server(
    client_id: str,
    spec: ServerSpec,
    *,
    timeout: float = 8.0,
) -> HandshakeResult:
    """Spawn a stdio MCP server and execute initialize + tools/list handshake."""
    started = time.monotonic()
    if not spec.command or not spec.command.strip():
        return HandshakeResult(
            server_name=spec.name,
            client_id=client_id,
            transport="stdio",
            ok=False,
            latency_ms=0.0,
            error="Missing stdio command.",
        )

    cmd = [spec.command.strip(), *spec.args]
    env = os.environ.copy()
    env.update(spec.env)

    creationflags = 0
    if sys.platform.startswith("win") and hasattr(subprocess, "CREATE_NO_WINDOW"):
        creationflags = subprocess.CREATE_NO_WINDOW

    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            cwd=spec.cwd or None,
            creationflags=creationflags,
        )
    except OSError as exc:
        return HandshakeResult(
            server_name=spec.name,
            client_id=client_id,
            transport="stdio",
            ok=False,
            latency_ms=(time.monotonic() - started) * 1000.0,
            error=f"Failed to spawn process: {exc}",
        )

    stdout_q: queue.Queue[bytes | None] = queue.Queue()
    stderr_lines: list[str] = []

    def _drain_stderr() -> None:
        if not proc.stderr:
            return
        try:
            for raw in iter(proc.stderr.readline, b""):
                stderr_lines.append(raw.decode("utf-8", errors="replace").rstrip())
                if len(stderr_lines) >= 40:
                    break
        except Exception:
            pass

    t_out = threading.Thread(
        target=_reader_thread, args=(proc.stdout, stdout_q), daemon=True
    )
    t_err = threading.Thread(target=_drain_stderr, daemon=True)
    t_out.start()
    t_err.start()

    deadline = started + timeout
    try:
        init_req = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "mcp-remedy", "version": __version__},
            },
        }
        assert proc.stdin is not None
        proc.stdin.write((json.dumps(init_req) + "\n").encode("utf-8"))
        proc.stdin.flush()

        init_resp, noise = _read_jsonrpc_response(stdout_q, 1, deadline)
        if init_resp is None:
            exit_code = proc.poll()
            _terminate_process(proc)
            t_err.join(timeout=0.5)
            elapsed = (time.monotonic() - started) * 1000.0
            if exit_code is not None:
                err_msg = f"Process exited prematurely with code {exit_code} before initialize response."
            else:
                err_msg = f"Timed out after {timeout:.1f}s waiting for initialize response."
            if noise:
                err_msg += f" Non-JSON stdout detected: {noise[0][:120]!r}"
            return HandshakeResult(
                server_name=spec.name,
                client_id=client_id,
                transport="stdio",
                ok=False,
                latency_ms=elapsed,
                error=err_msg,
                stderr="\n".join(stderr_lines).strip() or None,
            )

        if "error" in init_resp:
            _terminate_process(proc)
            t_err.join(timeout=0.5)
            return HandshakeResult(
                server_name=spec.name,
                client_id=client_id,
                transport="stdio",
                ok=False,
                latency_ms=(time.monotonic() - started) * 1000.0,
                error=f"Initialize returned JSON-RPC error: {init_resp['error']}",
                stderr="\n".join(stderr_lines).strip() or None,
            )

        result_obj = init_resp.get("result") or {}
        server_info = result_obj.get("serverInfo") or {}
        protocol_ver = result_obj.get("protocolVersion")

        # Send initialized notification
        notif = {"jsonrpc": "2.0", "method": "notifications/initialized"}
        proc.stdin.write((json.dumps(notif) + "\n").encode("utf-8"))

        # Request tools/list
        tools_req = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
        proc.stdin.write((json.dumps(tools_req) + "\n").encode("utf-8"))
        proc.stdin.flush()

        tools_resp, _ = _read_jsonrpc_response(stdout_q, 2, deadline)
        tool_names: list[str] = []
        parsed_tools: list[ToolSchema] = []
        tool_count: int | None = None
        estimated_tokens = 0
        if tools_resp and isinstance(tools_resp.get("result"), dict):
            tools_list = tools_resp["result"].get("tools")
            if isinstance(tools_list, list):
                parsed_tools = parse_tool_schemas(tools_list)
                tool_count = len(parsed_tools)
                tool_names = [t.name for t in parsed_tools]
                estimated_tokens = sum(t.estimated_tokens for t in parsed_tools)

        elapsed = (time.monotonic() - started) * 1000.0
        return HandshakeResult(
            server_name=spec.name,
            client_id=client_id,
            transport="stdio",
            ok=True,
            latency_ms=elapsed,
            protocol_version=str(protocol_ver) if protocol_ver else None,
            server_name_reported=(
                str(server_info["name"]) if server_info.get("name") else None
            ),
            server_version=(
                str(server_info["version"]) if server_info.get("version") else None
            ),
            tool_count=tool_count,
            tool_names=tool_names,
            tools=parsed_tools,
            estimated_tokens=estimated_tokens,
            stderr="\n".join(stderr_lines).strip() or None,
        )
    except Exception as exc:
        return HandshakeResult(
            server_name=spec.name,
            client_id=client_id,
            transport="stdio",
            ok=False,
            latency_ms=(time.monotonic() - started) * 1000.0,
            error=f"Handshake exception: {exc}",
            stderr="\n".join(stderr_lines).strip() or None,
        )
    finally:
        _terminate_process(proc)
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            try:
                if stream:
                    stream.close()
            except Exception:
                pass


def probe_http_server(
    client_id: str,
    spec: ServerSpec,
    *,
    timeout: float = 8.0,
) -> HandshakeResult:
    """Probe an HTTP / SSE MCP server endpoint."""
    started = time.monotonic()
    url = (spec.url or "").strip()
    if not url:
        return HandshakeResult(
            server_name=spec.name,
            client_id=client_id,
            transport=spec.transport,
            ok=False,
            latency_ms=0.0,
            error="Missing server URL.",
        )

    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        **spec.headers,
    }
    payload = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "mcp-remedy", "version": __version__},
            },
        }
    ).encode("utf-8")

    req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            elapsed = (time.monotonic() - started) * 1000.0
            body = resp.read(65536).decode("utf-8", errors="replace")
            server_name_rep = None
            server_ver = None
            protocol_ver = None
            try:
                data = json.loads(body)
                if isinstance(data, dict) and isinstance(data.get("result"), dict):
                    res = data["result"]
                    protocol_ver = res.get("protocolVersion")
                    info = res.get("serverInfo") or {}
                    server_name_rep = info.get("name")
                    server_ver = info.get("version")
            except json.JSONDecodeError:
                pass
            return HandshakeResult(
                server_name=spec.name,
                client_id=client_id,
                transport=spec.transport,
                ok=True,
                latency_ms=elapsed,
                protocol_version=str(protocol_ver) if protocol_ver else None,
                server_name_reported=str(server_name_rep) if server_name_rep else None,
                server_version=str(server_ver) if server_ver else None,
            )
    except urllib.error.HTTPError as exc:
        elapsed = (time.monotonic() - started) * 1000.0
        # SSE endpoints may return 405 on POST when they expect GET
        if exc.code == 405 and spec.transport == "sse":
            return HandshakeResult(
                server_name=spec.name,
                client_id=client_id,
                transport="sse",
                ok=True,
                latency_ms=elapsed,
                error="Endpoint reachable (HTTP 405 on POST; expects GET SSE stream).",
            )
        return HandshakeResult(
            server_name=spec.name,
            client_id=client_id,
            transport=spec.transport,
            ok=False,
            latency_ms=elapsed,
            error=f"HTTP {exc.code}: {exc.reason}",
        )
    except Exception as exc:
        return HandshakeResult(
            server_name=spec.name,
            client_id=client_id,
            transport=spec.transport,
            ok=False,
            latency_ms=(time.monotonic() - started) * 1000.0,
            error=f"Connection failed: {exc}",
        )


def probe_server(
    client_id: str,
    spec: ServerSpec,
    *,
    timeout: float = 8.0,
) -> HandshakeResult:
    """Dispatch live probe based on server transport."""
    if spec.transport == "stdio":
        return probe_stdio_server(client_id, spec, timeout=timeout)
    if spec.transport in ("http", "sse"):
        return probe_http_server(client_id, spec, timeout=timeout)
    return HandshakeResult(
        server_name=spec.name,
        client_id=client_id,
        transport="unknown",
        ok=False,
        latency_ms=0.0,
        error="Unsupported or unknown transport.",
    )
