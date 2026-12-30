#!/usr/bin/env python3
"""Main entrypoint for the Siemens NX 11.0 MCP Server (nx_mcp).

Usage:
  Stdio mode (default — for LM Studio, Claude Desktop, Cursor, Antigravity, mcpo):
      python server.py

  HTTP JSON-RPC mode (for local LLM scripts, Open-WebUI, Ollama bridges):
      python server.py --http --host 127.0.0.1 --port 8765
"""

import argparse
import os
import sys

# Ensure project root is on sys.path regardless of CWD
PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
if PROJECT_DIR not in sys.path:
    sys.path.insert(0, PROJECT_DIR)

from nx_mcp import __server_name__, __version__
from nx_mcp.client import NxBridgeClient
from nx_mcp.protocol import McpServer, run_http, run_stdio


def parse_args(argv=None):
    p = argparse.ArgumentParser(
        prog="nx_mcp",
        description="Zero-dependency MCP server for Siemens NX 11.0 (stdio & HTTP).",
    )
    p.add_argument("--http", action="store_true", help="Run Streamable HTTP JSON-RPC server instead of stdio.")
    p.add_argument("--host", default="127.0.0.1", help="HTTP bind host (default: 127.0.0.1).")
    p.add_argument("--port", type=int, default=8765, help="HTTP bind port (default: 8765).")
    p.add_argument("--nx-host", default=None, help="NX 11.0 bridge host (default: 127.0.0.1).")
    p.add_argument("--nx-port", type=int, default=None, help="NX 11.0 bridge TCP port (default: 19876).")
    p.add_argument("--no-auto-launch", action="store_true", help="Do not auto-launch NX 11.0 when disconnected.")
    p.add_argument("--version", action="version", version="%s %s" % (__server_name__, __version__))
    return p.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    client = NxBridgeClient(
        host=args.nx_host,
        port=args.nx_port,
        auto_launch=False if args.no_auto_launch else None,
    )
    server = McpServer(client=client)

    if args.http:
        run_http(host=args.host, port=args.port, server=server)
    else:
        run_stdio(server=server)


if __name__ == "__main__":
    main()
