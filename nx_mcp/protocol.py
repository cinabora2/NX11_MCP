"""Pure-stdlib Model Context Protocol (MCP) JSON-RPC 2.0 server for NX 2412/2414 & Teamcenter.

Supports:
  1. stdio transport (LM Studio, Claude Desktop, Cursor, Antigravity, mcpo, Cline, etc.)
  2. Streamable HTTP / JSON-RPC + OpenAI tool-schema endpoint (Ollama, Open-WebUI, LAN GPU servers)
  3. Local-LLM tool profile filtering (full / core / modeling / teamcenter)
"""

import json
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __server_name__, __version__, config, resources
from .client import NxBridgeClient, NxBridgeError
from .tools import dispatch_tool, export_openai_tools, get_tools_for_profile


SUPPORTED_PROTOCOLS = ("2025-03-26", "2024-11-05")


def _log(msg):
    sys.stderr.write("[nx_mcp] %s\n" % msg)
    sys.stderr.flush()


class McpServer:
    """Core MCP JSON-RPC 2.0 dispatcher shared across stdio and HTTP transports."""

    def __init__(self, client=None, profile=None):
        self.client = client or NxBridgeClient()
        self.profile = (profile or config.get_tool_profile()).lower()
        self.tools = get_tools_for_profile(self.profile)
        self._lock = threading.Lock()

    def handle_message(self, msg):
        if not isinstance(msg, dict):
            return self._error(None, -32600, "Invalid Request: expected JSON object.")

        method = msg.get("method")
        req_id = msg.get("id")
        params = msg.get("params") or {}

        if req_id is None and method in (
            "notifications/initialized",
            "notifications/cancelled",
            "notifications/roots/list_changed",
        ):
            return None

        try:
            if method == "initialize":
                req_ver = params.get("protocolVersion", SUPPORTED_PROTOCOLS[0])
                ver = req_ver if req_ver in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0]
                return self._ok(
                    req_id,
                    {
                        "protocolVersion": ver,
                        "capabilities": {
                            "tools": {"listChanged": False},
                            "resources": {"subscribe": False, "listChanged": False},
                            "prompts": {"listChanged": False},
                        },
                        "serverInfo": {
                            "name": __server_name__,
                            "version": __version__,
                        },
                        "instructions": (
                            "Siemens NX 2412/2414 & Teamcenter CAD MCP Server (profile=%s, %d tools). "
                            "Units default to millimeters (mm). Call nx_status or nx_tc_status first to check "
                            "whether NX is in Native or Teamcenter Managed Mode. In Teamcenter mode, open items "
                            "using @DB/ItemID/Rev (or item_id + revision) and create parts via nx_tc_create_item. "
                            "Never bypass Teamcenter locks; report read-only/released status to the user."
                        ) % (self.profile, len(self.tools)),
                    },
                )

            if method == "ping":
                return self._ok(req_id, {})

            if method == "tools/list":
                return self._ok(req_id, {"tools": self.tools})

            if method == "tools/call":
                name = params.get("name", "")
                args = params.get("arguments") or {}
                if not name:
                    return self._error(req_id, -32602, "Missing required parameter 'name'.")
                with self._lock:
                    try:
                        res = dispatch_tool(name, args, self.client)
                        is_err = not bool(res.get("ok", True))
                    except NxBridgeError as be:
                        res = {"ok": False, "error": str(be)}
                        is_err = True
                    except Exception as exc:
                        res = {"ok": False, "error": str(exc), "type": type(exc).__name__}
                        is_err = True

                text = json.dumps(res, ensure_ascii=False, separators=(",", ":"))
                return self._ok(
                    req_id,
                    {
                        "content": [{"type": "text", "text": text}],
                        "isError": is_err,
                    },
                )

            if method == "resources/list":
                return self._ok(req_id, {"resources": resources.RESOURCES})

            if method == "resources/read":
                uri = params.get("uri", "")
                if not uri:
                    return self._error(req_id, -32602, "Missing required parameter 'uri'.")
                with self._lock:
                    contents = resources.read_resource(uri, self.client)
                return self._ok(req_id, {"contents": contents})

            if method == "prompts/list":
                return self._ok(req_id, {"prompts": resources.PROMPTS})

            if method == "prompts/get":
                pname = params.get("name", "")
                pargs = params.get("arguments") or {}
                result = resources.get_prompt(pname, pargs)
                return self._ok(req_id, result)

            return self._error(req_id, -32601, "Method not found: %s" % method)

        except KeyError as ke:
            return self._error(req_id, -32602, str(ke))
        except Exception as exc:
            _log("Unhandled error in %s: %s" % (method, traceback.format_exc()))
            return self._error(req_id, -32603, "Internal error: %s" % exc)

    @staticmethod
    def _ok(req_id, result):
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    @staticmethod
    def _error(req_id, code, message):
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def run_stdio(server=None):
    srv = server or McpServer()
    stdin = sys.stdin.buffer
    stdout = sys.stdout.buffer

    while True:
        raw_line = stdin.readline()
        if not raw_line:
            break
        line = raw_line.decode("utf-8", errors="replace").strip()
        if not line:
            continue

        try:
            payload = json.loads(line)
        except json.JSONDecodeError as exc:
            resp = srv._error(None, -32700, "Parse error: %s" % exc)
            stdout.write((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
            stdout.flush()
            continue

        if isinstance(payload, list):
            responses = []
            for item in payload:
                r = srv.handle_message(item)
                if r is not None:
                    responses.append(r)
            if responses:
                stdout.write((json.dumps(responses, ensure_ascii=False) + "\n").encode("utf-8"))
                stdout.flush()
        else:
            resp = srv.handle_message(payload)
            if resp is not None:
                stdout.write((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
                stdout.flush()


def run_http(host="127.0.0.1", port=8765, server=None):
    srv = server or McpServer()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            _log("HTTP %s - %s" % (self.address_string(), fmt % args))

        def _send_json(self, code, obj):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Mcp-Session-Id")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.end_headers()
            self.wfile.write(body)

        def do_OPTIONS(self):
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Mcp-Session-Id")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            if self.path in ("/", "/health"):
                self._send_json(
                    200,
                    {
                        "server": __server_name__,
                        "version": __version__,
                        "profile": srv.profile,
                        "transport": srv.client.active_transport(),
                        "nx_connected": srv.client.is_alive(timeout=1.0),
                        "tools_count": len(srv.tools),
                        "endpoints": {
                            "mcp_jsonrpc": "POST /mcp",
                            "openai_tools": "GET /tools",
                            "health": "GET /health",
                        },
                    },
                )
            elif self.path == "/tools":
                self._send_json(200, {"tools": export_openai_tools(profile=srv.profile)})
            else:
                self._send_json(404, {"error": "Not found"})

        def do_POST(self):
            if self.path not in ("/mcp", "/rpc", "/"):
                self._send_json(404, {"error": "Use POST /mcp for MCP JSON-RPC 2.0"})
                return
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b""
            try:
                payload = json.loads(raw.decode("utf-8"))
            except Exception as exc:
                self._send_json(400, srv._error(None, -32700, "Parse error: %s" % exc))
                return

            if isinstance(payload, list):
                resps = [r for r in (srv.handle_message(item) for item in payload) if r is not None]
                self._send_json(200, resps)
            else:
                resp = srv.handle_message(payload)
                if resp is None:
                    self.send_response(202)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                else:
                    self._send_json(200, resp)

    httpd = ThreadingHTTPServer((host, port), Handler)
    _log(
        "HTTP MCP server (%s, profile=%s, %d tools) listening on http://%s:%d/mcp"
        % (__version__, srv.profile, len(srv.tools), host, port)
    )
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
