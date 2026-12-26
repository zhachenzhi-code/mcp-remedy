"""Minimal runnable MCP stdio server used by handshake tests."""

from __future__ import annotations

import argparse
import json
import sys
import time


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--mode",
        choices=[
            "healthy",
            "crash",
            "slow",
            "noisy",
            "chatty",
            "paged",
            "loop",
            "error",
            "hang",
            "no-tools",
            "invalid",
            "bad-init",
        ],
        default="healthy",
    )
    args = parser.parse_args()

    if args.mode == "crash":
        sys.stderr.write("FATAL: simulated startup crash (missing API key)\n")
        sys.stderr.flush()
        return 2

    if args.mode == "slow":
        time.sleep(5.0)
        return 0

    if args.mode == "chatty":
        sys.stderr.write(("DEBUG: " + "a" * 512 + "\n") * 800 + "last line\n")
        sys.stderr.flush()
    if args.mode == "noisy":
        sys.stdout.write("DEBUG: banner line before jsonrpc\n")
        sys.stdout.flush()

    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        msg = json.loads(raw)
        method = msg.get("method")
        msg_id = msg.get("id")

        if method == "initialize":
            resp = {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "fake-mcp", "version": "1.2.3"},
                },
            }
            if args.mode == "no-tools":
                resp["result"]["capabilities"] = {}
            elif args.mode == "bad-init":
                resp["result"] = []
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
        elif method == "tools/list":
            if args.mode == "no-tools":
                return 3
            if args.mode == "hang":
                time.sleep(5)
            resp = {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "tools": [
                        {"name": "echo", "description": "Echo text"},
                        {"name": "ping", "description": "Ping server"},
                    ]
                },
            }
            if args.mode == "no-tools":
                resp["result"]["capabilities"] = {}
            elif args.mode == "bad-init":
                resp["result"] = []
            if args.mode == "error":
                resp = {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32603, "message": "denied"},
                }
            elif args.mode == "invalid":
                resp["result"]["tools"] = [42]
            elif args.mode == "loop":
                resp["result"]["nextCursor"] = "same"
            elif args.mode == "paged":
                if msg["params"] == {"cursor": "page-2"}:
                    resp["result"] = {"tools": [{"name": "last"}]}
                else:
                    resp["result"]["nextCursor"] = "page-2"
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
        elif method == "notifications/initialized":
            continue
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
