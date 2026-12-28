"""Bounded MCP probes with one shared deadline for all handshake stages."""

from __future__ import annotations

import contextlib
import json
import os
import queue
import signal
import subprocess
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
from pathlib import PureWindowsPath
from typing import Any, BinaryIO

from .counting import ESTIMATOR, Counter
from .diagnostics import can_wrap_batch, is_batch_runner
from .http_transport import HTTPTransport
from .jsonc import strict_loads
from .models import ClientConfig, HandshakeResult, ServerSpec
from .protocol import MAX_MESSAGE, MCP_PROTOCOL_VERSION, handshake, remaining

__all__ = [
    "MCP_PROTOCOL_VERSION",
    "probe_configs",
    "probe_http_server",
    "probe_server",
    "probe_stdio_server",
]


def _windows_argv(command: str, args: list[str]) -> list[str]:
    path = PureWindowsPath(command)
    # Windows may dispatch a batch file through cmd even with shell=False.
    shell = path.name.lower() in ("cmd", "cmd.exe")
    batch = path.suffix.lower() in (".bat", ".cmd") or is_batch_runner(command)
    if (shell or batch) and not can_wrap_batch(command, args):
        raise ValueError(
            "Unsafe Windows shell arguments or batch path. Use a native executable."
        )
    if shell:
        for i, arg in enumerate(args[:-1]):
            if arg.lower() in ("/c", "/k") and not can_wrap_batch(args[i + 1], []):
                raise ValueError("Ambiguous Windows shell command. Use a native executable.")
    return [command, *args]


class StdioTransport:
    version: str | None = None

    def __init__(self, spec: ServerSpec, deadline: float):
        command = (spec.command or "").strip()
        if not command:
            raise ValueError("Missing stdio command.")
        self.deadline = deadline
        self.output: queue.Queue[bytes | None] = queue.Queue(maxsize=16)
        self.outgoing: queue.Queue[bytes | None] = queue.Queue()
        self.errors: deque[str] = deque(maxlen=40)
        self.stop = threading.Event()
        command = os.path.expanduser(command)
        argv = _windows_argv(command, spec.args) if os.name == "nt" else [command, *spec.args]
        self.job = None
        if os.name == "nt":
            from .windows_job import WindowsJob

        self.proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            # Same-key self references inherit the caller's value after extraction.
            env={
                **os.environ,
                **{
                    k: v
                    for k, v in spec.env.items()
                    if v not in ("${" + k + "}", "${env:" + k + "}", "{env:" + k + "}")
                },
            },
            cwd=os.path.expandvars(os.path.expanduser(spec.cwd)) if spec.cwd else None,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            start_new_session=os.name == "posix",
        )
        self.workers = []
        try:
            if os.name == "nt":
                self.job = WindowsJob(self.proc)
            assert self.proc.stdout and self.proc.stderr and self.proc.stdin
            for target, args in (
                (self._write, (self.proc.stdin,)),
                (self._read, (self.proc.stdout, False)),
                (self._read, (self.proc.stderr, True)),
            ):
                thread = threading.Thread(target=target, args=args, daemon=True)
                thread.start()
                self.workers.append(thread)
        except BaseException:
            # The caller has no session to close if thread startup fails.
            self.close()
            raise

    def _write(self, stream: BinaryIO) -> None:
        # A peer can stop reading mid-page. Keep pipe writes off the deadline thread.
        with contextlib.suppress(OSError, ValueError), stream:
            while (data := self.outgoing.get()) is not None:
                stream.write(data)
                stream.flush()

    def _read(self, stream: BinaryIO, stderr: bool) -> None:
        # Keep draining stderr even when the retained tail is full.
        with stream, contextlib.suppress(OSError, ValueError):
            while True:
                raw = stream.readline(1024 if stderr else MAX_MESSAGE + 1)
                if stderr:
                    if not raw:
                        return
                    self.errors.append(raw.decode("utf-8", errors="replace").rstrip())
                    continue
                while not self.stop.is_set():
                    try:
                        self.output.put(raw or None, timeout=0.05)
                        break
                    except queue.Full:
                        continue
                if not raw or self.stop.is_set():
                    return

    def send(self, message: dict[str, Any]) -> Any:
        method = message["method"]
        assert self.proc.stdin
        remaining(self.deadline)
        self.outgoing.put(json.dumps(message).encode() + b"\n")
        if "id" not in message:
            return None
        noisy = False
        while True:
            try:
                raw = self.output.get(timeout=remaining(self.deadline))
            except (TimeoutError, queue.Empty) as exc:
                raise TimeoutError(f"Timed out waiting for {method} response.") from exc
            if raw is None:
                note = " Non-JSON stdout detected." if noisy else ""
                raise ValueError(f"Process closed stdout before {method} response.{note}")
            if len(raw) > MAX_MESSAGE:
                raise ValueError(f"{method}: response too large")
            try:
                data = strict_loads(raw.decode("utf-8-sig"))
            except (ValueError, UnicodeError):
                noisy = True
                continue
            if (
                isinstance(data, dict)
                and data.get("id") == message["id"]
                and "method" not in data
            ):
                return data

    def close(self) -> None:
        self.stop.set()
        self.outgoing.put(None)
        # Deliver the initialized notification even for servers with no tools.
        if self.workers:
            self.workers[0].join(timeout=0.05)
        with contextlib.suppress(subprocess.TimeoutExpired):
            self.proc.wait(timeout=0.05)
        if os.name == "posix":
            with contextlib.suppress(ProcessLookupError):
                os.killpg(self.proc.pid, signal.SIGTERM)
            with contextlib.suppress(subprocess.TimeoutExpired):
                self.proc.wait(timeout=0.25)
            # The leader can exit while a descendant still holds the pipes open.
            with contextlib.suppress(ProcessLookupError):
                os.killpg(self.proc.pid, signal.SIGKILL)
        else:
            if self.job:
                with contextlib.suppress(OSError):
                    self.job.close()
            if self.proc.poll() is None:
                self.proc.kill()
        self.proc.wait()
        for worker in self.workers:
            worker.join(timeout=0.5)
        for stream in (self.proc.stdin, self.proc.stdout, self.proc.stderr)[
            len(self.workers) :
        ]:
            if stream:
                stream.close()


def probe_server(
    client_id: str,
    spec: ServerSpec,
    *,
    timeout: float = 8.0,
    deep: bool = False,
    counter: Counter = ESTIMATOR,
) -> HandshakeResult:
    start = time.monotonic()
    result = HandshakeResult(spec.name, client_id, spec.transport, False, 0)
    session = None
    try:
        invalid = spec.invalid_fields()
        if invalid:
            raise ValueError("Invalid server fields: " + ", ".join(invalid))
        if spec.transport == "stdio":
            session = StdioTransport(spec, start + timeout)
        elif spec.transport in ("http", "sse"):
            session = HTTPTransport(spec, start + timeout)
            session.deep = deep
        else:
            raise ValueError("Unsupported or unknown transport.")
        handshake(session, result, deep=deep, counter=counter)
        result.ok = True
    except (
        ValueError,
        TypeError,
        RuntimeError,
        OverflowError,
        OSError,
        HTTPException,
        subprocess.SubprocessError,
    ) as exc:
        result.error = str(exc) or type(exc).__name__
    finally:
        result.latency_ms = (time.monotonic() - start) * 1000
        if session is not None:
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                session.close()
            if isinstance(session, StdioTransport):
                result.stderr = "\n".join(list(session.errors)).strip() or None
    return result


# Keep the v0.2 module entry points available to library callers.
probe_stdio_server = probe_server
probe_http_server = probe_server


def probe_configs(
    configs: list[ClientConfig],
    *,
    server: str | None,
    timeout: float,
    jobs: int,
    deep: bool = False,
    counter: Counter = ESTIMATOR,
) -> list[HandshakeResult]:
    """Start at most jobs probes at once and report them in discovery order."""
    tasks = [
        (cfg, spec)
        for cfg in configs
        if not cfg.parse_error
        for spec in cfg.servers.values()
        if not spec.disabled and (server is None or server == spec.name)
    ]

    def run(pair: tuple[ClientConfig, ServerSpec]) -> HandshakeResult:
        cfg, spec = pair
        options = {"deep": True} if deep else {}
        if counter.mode == "exact":
            options["counter"] = counter
        result = probe_server(cfg.client_id, spec, timeout=timeout, **options)
        result.config_path = str(cfg.path)
        result.scope = cfg.scope
        return result

    if jobs == 1 or len(tasks) < 2:
        return [run(pair) for pair in tasks]
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        return list(pool.map(run, tasks))
