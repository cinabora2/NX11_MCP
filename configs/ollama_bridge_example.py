#!/usr/bin/env python3
"""Zero-dependency example: Connect a local Ollama / LM Studio / llama.cpp model to Siemens NX (11.0 / 2412 / 2414 + Teamcenter) via nx_mcp.

Works with any OpenAI-compatible local chat/completions endpoint:
  - Ollama:     http://127.0.0.1:11434/v1/chat/completions  (e.g. qwen2.5-coder:14b, llama3.1:8b)
  - LM Studio:  http://127.0.0.1:1234/v1/chat/completions
  - llama.cpp:  http://127.0.0.1:8080/v1/chat/completions

Usage (NX 2414 + Teamcenter):
  1. Open NX 2414 from Teamcenter, then play bridge\\nx_mcp_journal_bridge.py (Alt+F8).
  2. Start nx_mcp HTTP server in one terminal:
       python server.py --http --port 8765 --profile teamcenter --transport auto --no-auto-launch
  3. Run this script in another terminal:
       python configs/ollama_bridge_example.py --model qwen2.5-coder:14b "Aktif Teamcenter parcasini incele, hacim ve kutle ozelliklerini raporla"
"""

import argparse
import json
import sys
import urllib.request


def http_json(url, payload=None, timeout=120):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def mcp_call_tool(mcp_url, name, arguments, call_id):
    resp = http_json(
        mcp_url,
        {
            "jsonrpc": "2.0",
            "id": call_id,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
    )
    if "error" in resp:
        return json.dumps({"ok": False, "error": resp["error"]})
    return resp["result"]["content"][0]["text"]


def main():
    p = argparse.ArgumentParser(description="Local LLM -> Siemens NX (11.0 / 2412 / 2414 + Teamcenter) MCP Agent Bridge")
    p.add_argument("prompt", help="CAD instruction for the local LLM")
    p.add_argument("--llm-url", default="http://127.0.0.1:11434/v1/chat/completions", help="OpenAI-compatible local LLM URL")
    p.add_argument("--model", default="qwen2.5-coder:14b", help="Local model name")
    p.add_argument("--mcp-base", default="http://127.0.0.1:8765", help="nx_mcp HTTP base URL")
    p.add_argument("--max-steps", type=int, default=12, help="Max tool-calling rounds")
    args = p.parse_args()

    # Fetch OpenAI-formatted tools directly from nx_mcp (already filtered by server --profile)
    tools = http_json(args.mcp_base.rstrip("/") + "/tools")["tools"]
    mcp_rpc_url = args.mcp_base.rstrip("/") + "/mcp"

    messages = [
        {
            "role": "system",
            "content": (
                "You are a Siemens NX (11.0 / 2412 / 2414) & Teamcenter CAD automation assistant. "
                "First check nx_status (and nx_tc_status if Teamcenter Managed Mode is active). "
                "In Teamcenter Managed Mode, never invent local .prt paths for new parts (use nx_tc_create_item) "
                "and check is_read_only before editing; if read-only/released, inform the user to check out or revise in Teamcenter. "
                "Work in millimeters (mm), verify results with nx_measure_mass_properties or nx_inspect_part, and save cleanly."
            ),
        },
        {"role": "user", "content": args.prompt},
    ]

    for step in range(1, args.max_steps + 1):
        reply = http_json(
            args.llm_url,
            {
                "model": args.model,
                "messages": messages,
                "tools": tools,
                "tool_choice": "auto",
                "temperature": 0.1,
            },
        )
        msg = reply["choices"][0]["message"]
        messages.append(msg)

        tool_calls = msg.get("tool_calls") or []
        if not tool_calls:
            print("\n=== MODEL RESPONSE ===\n%s" % (msg.get("content") or ""))
            return

        for idx, tc in enumerate(tool_calls):
            fn = tc["function"]
            tname = fn["name"]
            raw_args = fn.get("arguments", "{}")
            targs = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {})
            print("[Step %d] Calling %s(%s)" % (step, tname, json.dumps(targs, ensure_ascii=False)))
            result_text = mcp_call_tool(mcp_rpc_url, tname, targs, step * 100 + idx)
            print("         -> %s" % result_text[:200])
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.get("id", "call_%d_%d" % (step, idx)),
                    "name": tname,
                    "content": result_text,
                }
            )

    print("Reached max steps (%d)." % args.max_steps)


if __name__ == "__main__":
    main()
