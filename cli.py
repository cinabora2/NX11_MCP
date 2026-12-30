#!/usr/bin/env python3
"""Command-line utility for inspecting, testing, and benchmarking nx_mcp."""

import argparse
import json
import os
import sys
import time

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
if PROJECT_DIR not in sys.path:
    sys.path.insert(0, PROJECT_DIR)

from nx_mcp.client import NxBridgeClient
from nx_mcp.tools import TOOLS, dispatch_tool, export_openai_tools


def main():
    p = argparse.ArgumentParser(description="CLI helper for Siemens NX 11.0 MCP Server")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Check NX 11.0 bridge status")
    sub.add_parser("launch", help="Launch NX 11.0 with MCP bridge")
    sub.add_parser("tools", help="List all available MCP tools")
    sub.add_parser("export-tools", help="Export OpenAI/Ollama tool schemas as JSON")

    c_call = sub.add_parser("call", help="Directly invoke an MCP tool")
    c_call.add_argument("tool_name", help="Tool name (e.g. nx_create_block)")
    c_call.add_argument("args_json", nargs="?", default="{}", help="JSON arguments")

    c_bench = sub.add_parser("benchmark", help="Measure round-trip latency to live NX 11.0")
    c_bench.add_argument("-n", type=int, default=20, help="Number of ping iterations")

    args = p.parse_args()
    client = NxBridgeClient()

    if args.cmd == "tools":
        for i, t in enumerate(TOOLS, 1):
            print("%2d. %-28s %s" % (i, t["name"], t["description"]))
        return

    if args.cmd == "export-tools":
        print(json.dumps(export_openai_tools(), indent=2, ensure_ascii=False))
        return

    if args.cmd == "status":
        print(json.dumps(dispatch_tool("nx_status", {}, client), indent=2, ensure_ascii=False))
        return

    if args.cmd == "launch":
        t0 = time.perf_counter()
        res = dispatch_tool("nx_launch", {}, client)
        res["elapsed_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return

    if args.cmd == "call":
        tool_args = json.loads(args.args_json)
        t0 = time.perf_counter()
        res = dispatch_tool(args.tool_name, tool_args, client)
        elapsed = round((time.perf_counter() - t0) * 1000, 1)
        print(json.dumps({"elapsed_ms": elapsed, "result": res}, indent=2, ensure_ascii=False))
        return

    if args.cmd == "benchmark":
        if not client.is_alive():
            print("Launching NX 11.0 first...")
            client.launch_nx()
        times = []
        for _ in range(args.n):
            t0 = time.perf_counter()
            r = client.call("ping", {})
            assert r.get("ok"), r
            times.append((time.perf_counter() - t0) * 1000.0)
        times.sort()
        avg = sum(times) / len(times)
        p50 = times[len(times) // 2]
        p95 = times[int(len(times) * 0.95) - 1]
        print(
            "NX 11.0 Live Bridge Ping (%d calls): avg=%.2f ms, p50=%.2f ms, p95=%.2f ms, min=%.2f ms, max=%.2f ms"
            % (len(times), avg, p50, p95, times[0], times[-1])
        )


if __name__ == "__main__":
    main()
