#!/usr/bin/env python3
"""Comprehensive offline verification suite for nx_mcp (Branch 2414: NX 2412/2414 + Teamcenter).

Runs completely without Siemens NX 2414 installed by combining:
  1. Static syntax & stdlib-only audit across all Python files.
  2. 100% action-name parity verification across tools.py, nx_mcp_journal_bridge.py, and NxMcpBridge.cs.
  3. Tool schema & local-LLM profile validation (core / modeling / teamcenter / full).
  4. Teamcenter environment detection & auto_launch safety checks.
  5. Live end-to-end dual-transport (TCP + File-IPC + firewall fallback) tests via a Mock NX 2414/TC bridge
     exercising MCP stdio, MCP HTTP, resources, prompts, @DB/ formatting, and CLI commands.
"""

import ast
import glob
import json
import os
import py_compile
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from nx_mcp import __server_name__, __version__, config
from nx_mcp.client import NxBridgeClient
from nx_mcp.tools import TOOLS, _ACTION_MAP, get_tools_for_profile


# -----------------------------------------------------------------------------
# Mock NX 2414 + Teamcenter Bridge (TCP + File-IPC)
# -----------------------------------------------------------------------------
class MockNx2414TcBridge:
    def __init__(self, ipc_dir, enable_tcp=True):
        self.ipc_dir = ipc_dir
        self.req_dir = os.path.join(ipc_dir, "requests")
        self.res_dir = os.path.join(ipc_dir, "responses")
        self.hb_path = os.path.join(ipc_dir, "bridge_heartbeat.json")
        os.makedirs(self.req_dir, exist_ok=True)
        os.makedirs(self.res_dir, exist_ok=True)

        self.enable_tcp = enable_tcp
        self.port = 0
        self.running = True
        self.calls = []
        self._sock = None
        self._threads = []

    def _handle(self, req):
        action = req.get("action")
        params = req.get("params") or {}
        self.calls.append((action, params))

        if action in ("ping", "status"):
            return {
                "ok": True,
                "bridge_kind": "python_journal_mock",
                "nx_version": "2414.1000",
                "python_version": "3.11.9",
                "is_teamcenter_managed": True,
                "work_part": "@DB/001234/A",
            }
        if action == "tc_status":
            return {
                "ok": True,
                "is_teamcenter_managed": True,
                "item_id": "001234",
                "revision": "A",
                "is_read_only": False,
                "tc_attributes": {"DB_PART_NO": "001234", "DB_PART_REV": "A"},
            }
        if action == "tc_search":
            iid = params.get("item_id") or "001234"
            return {
                "ok": True,
                "item_id": iid,
                "revision_count": 2,
                "revisions": [
                    {"revision": "A", "spec": "@DB/%s/A" % iid},
                    {"revision": "B", "spec": "@DB/%s/B" % iid},
                ],
            }
        if action == "tc_create_item":
            iid = params.get("item_id") or "009876"
            rev = params.get("revision") or "A"
            return {
                "ok": True,
                "name": iid,
                "full_path": "@DB/%s/%s" % (iid, rev),
                "units": params.get("units", "mm"),
                "teamcenter_managed": True,
            }
        if action == "open_part":
            return {
                "ok": True,
                "full_path": params.get("path"),
                "is_teamcenter_managed": True,
            }
        if action == "assembly_add":
            return {
                "ok": True,
                "part_path": params.get("part_path"),
                "display_name": params.get("component_name") or "COMP_1",
            }
        if action == "save_part" and params.get("simulate_readonly"):
            return {
                "ok": False,
                "error": "Part is Read-Only / Released in Teamcenter",
                "hint": "Ask user to check out or revise the item in Teamcenter.",
            }
        if action == "shutdown_bridge":
            self.running = False
            return {"ok": True, "message": "Mock bridge stopping."}
        return {"ok": True, "echo_action": action, "echo_params": params}

    def start(self):
        if self.enable_tcp:
            self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self._sock.bind(("127.0.0.1", 0))
            self.port = self._sock.getsockname()[1]
            self._sock.listen(8)
            self._sock.settimeout(0.1)
            t_tcp = threading.Thread(target=self._tcp_loop, daemon=True)
            t_tcp.start()
            self._threads.append(t_tcp)

        self._write_hb()
        t_ipc = threading.Thread(target=self._ipc_loop, daemon=True)
        t_ipc.start()
        self._threads.append(t_ipc)

    def _write_hb(self):
        tmp = self.hb_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"ts": time.time(), "pid": os.getpid(), "tc": True, "tcp": self.enable_tcp}, f)
        os.replace(tmp, self.hb_path)

    def _tcp_loop(self):
        while self.running:
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                buf = b""
                while not buf.endswith(b"\n"):
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    buf += chunk
                if buf:
                    req = json.loads(buf.decode("utf-8-sig"))
                    resp = self._handle(req)
                    conn.sendall((json.dumps(resp) + "\n").encode("utf-8"))
            finally:
                conn.close()

    def _ipc_loop(self):
        last_hb = time.time()
        while self.running:
            if time.time() - last_hb >= 1.0:
                last_hb = time.time()
                self._write_hb()
            for rf in sorted(glob.glob(os.path.join(self.req_dir, "*.json"))):
                try:
                    with open(rf, "r", encoding="utf-8-sig") as f:
                        env = json.load(f)
                    os.remove(rf)
                    rid = env.get("id") or os.path.splitext(os.path.basename(rf))[0]
                    resp = self._handle(env)
                    tmp = os.path.join(self.res_dir, rid + ".tmp")
                    fin = os.path.join(self.res_dir, rid + ".json")
                    with open(tmp, "w", encoding="utf-8") as f:
                        json.dump(resp, f)
                    os.replace(tmp, fin)
                except OSError:
                    pass
            time.sleep(0.01)

    def stop(self):
        self.running = False
        if self._sock:
            try:
                self._sock.close()
            except OSError:
                pass
        for t in self._threads:
            t.join(timeout=1.0)


# -----------------------------------------------------------------------------
# Tests
# -----------------------------------------------------------------------------
def test_1_py_compile_and_stdlib_only():
    py_files = []
    for base, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__", "nx_startup")]
        for fn in files:
            if fn.endswith(".py"):
                py_files.append(os.path.join(base, fn))

    assert len(py_files) >= 10, "Expected at least 10 Python files"
    stdlib = set(getattr(sys, "stdlib_module_names", ()))
    allowed_extra = {"nx_mcp", "NXOpen", "build_bridge"}

    for path in py_files:
        py_compile.compile(path, doraise=True)
        with open(path, "r", encoding="utf-8") as f:
            tree = ast.parse(f.read(), filename=path)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if stdlib and top not in stdlib and top not in allowed_extra:
                        raise AssertionError("Non-stdlib import '%s' in %s" % (top, path))
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                top = node.module.split(".")[0]
                if stdlib and top not in stdlib and top not in allowed_extra:
                    raise AssertionError("Non-stdlib import '%s' in %s" % (top, path))

    print("[PASS] 1. py_compile & 100%% stdlib-only check (%d Python files)" % len(py_files))


def test_2_action_parity():
    expected_actions = set(_ACTION_MAP.values()) | {"ping", "shutdown_bridge"}

    # Parse bridge/nx_mcp_journal_bridge.py _HANDLERS keys
    jb_path = os.path.join(ROOT, "bridge", "nx_mcp_journal_bridge.py")
    with open(jb_path, "r", encoding="utf-8") as f:
        jb_tree = ast.parse(f.read(), filename=jb_path)
    py_handlers = set()
    for node in jb_tree.body:
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id == "_HANDLERS" and isinstance(node.value, ast.Dict):
                    for k in node.value.keys:
                        if isinstance(k, ast.Constant) and isinstance(k.value, str):
                            py_handlers.add(k.value)

    missing_py = expected_actions - py_handlers
    assert not missing_py, "Missing actions in nx_mcp_journal_bridge.py: %s" % missing_py

    # Parse bridge/NxMcpBridge.cs Dispatch switch cases
    cs_path = os.path.join(ROOT, "bridge", "NxMcpBridge.cs")
    with open(cs_path, "r", encoding="utf-8") as f:
        cs_src = f.read()
    m_disp = re.search(r"Dispatch\(Dictionary<string, object> req\)\s*\{(.*?)\n    \}", cs_src, re.S)
    assert m_disp, "Could not locate Dispatch() in NxMcpBridge.cs"
    cs_handlers = set(re.findall(r'case\s+"([a-z0-9_]+)"\s*:', m_disp.group(1)))

    missing_cs = expected_actions - cs_handlers
    assert not missing_cs, "Missing actions in NxMcpBridge.cs: %s" % missing_cs

    # Verify both bridges use UF.IsUgmanagerActive (NOT Ugmgr.IsUgmanagerActive)
    assert "UFSession.GetUFSession().UF.IsUgmanagerActive" in cs_src, "C# bridge must use UF.IsUgmanagerActive"
    with open(jb_path, "r", encoding="utf-8") as f:
        jb_src = f.read()
    assert "_uf().UF.IsUgmanagerActive()" in jb_src, "Python journal bridge must use UF.IsUgmanagerActive()"

    print("[PASS] 2. 100%% action parity across tools.py (%d), Python journal (%d), C# bridge (%d)" % (
        len(expected_actions), len(py_handlers), len(cs_handlers)
    ))


def test_3_profiles_and_tc_config():
    assert __server_name__ == "nx2414-mcp"
    assert "2414" in __version__
    assert len(TOOLS) == 39, "Expected 39 tools, got %d" % len(TOOLS)

    counts = {p: len(get_tools_for_profile(p)) for p in ("core", "modeling", "teamcenter", "full")}
    assert counts["full"] == 39
    assert 10 <= counts["core"] <= 18, "Unexpected core count: %s" % counts
    assert 20 <= counts["teamcenter"] <= 30, "Unexpected teamcenter count: %s" % counts
    assert 25 <= counts["modeling"] <= 34, "Unexpected modeling count: %s" % counts

    # Teamcenter env heuristic must disable auto_launch automatically
    old_tc = os.environ.get("TC_ROOT")
    old_al = os.environ.get("NX_MCP_AUTO_LAUNCH")
    try:
        os.environ["TC_ROOT"] = r"C:\Siemens\Teamcenter14"
        os.environ.pop("NX_MCP_AUTO_LAUNCH", None)
        assert config.is_teamcenter_env() is True
        assert config.get_auto_launch() is False, "auto_launch must default OFF when TC_ROOT is set"
    finally:
        if old_tc is None:
            os.environ.pop("TC_ROOT", None)
        else:
            os.environ["TC_ROOT"] = old_tc
        if old_al is not None:
            os.environ["NX_MCP_AUTO_LAUNCH"] = old_al

    print("[PASS] 3. Tool profiles %s & Teamcenter auto-launch safety verified" % counts)


def test_4_dual_transport_and_firewall_fallback():
    with tempfile.TemporaryDirectory(prefix="nx2414_ipc_") as ipc_dir:
        # 4a. Both TCP and File-IPC active
        bridge = MockNx2414TcBridge(ipc_dir, enable_tcp=True)
        bridge.start()
        try:
            c_tcp = NxBridgeClient(port=bridge.port, transport="tcp", ipc_dir=ipc_dir, auto_launch=False)
            r1 = c_tcp.call("tc_status", {})
            assert r1["ok"] and r1["item_id"] == "001234"
            assert c_tcp.active_transport() == "tcp"

            c_ipc = NxBridgeClient(port=bridge.port, transport="file_ipc", ipc_dir=ipc_dir, auto_launch=False)
            r2 = c_ipc.call("tc_search", {"item_id": "005555"})
            assert r2["ok"] and r2["revisions"][1]["spec"] == "@DB/005555/B"
            assert c_ipc.active_transport() == "file_ipc"
        finally:
            bridge.stop()

    with tempfile.TemporaryDirectory(prefix="nx2414_fw_") as ipc_dir:
        # 4b. Simulate strict firewall: TCP disabled, only File-IPC active; client in `auto` mode
        bridge = MockNx2414TcBridge(ipc_dir, enable_tcp=False)
        bridge.start()
        try:
            # Pick an unused closed port
            s = socket.socket()
            s.bind(("127.0.0.1", 0))
            closed_port = s.getsockname()[1]
            s.close()

            c_auto = NxBridgeClient(port=closed_port, transport="auto", ipc_dir=ipc_dir, auto_launch=False)
            assert c_auto.is_alive(timeout=1.0), "auto mode must detect live File-IPC heartbeat when TCP is blocked"
            r = c_auto.call("tc_create_item", {"item_type": "Design", "item_id": "007777", "revision": "A"})
            assert r["ok"] and r["full_path"] == "@DB/007777/A"
            assert c_auto.active_transport() == "file_ipc"
        finally:
            bridge.stop()

    print("[PASS] 4. Dual-transport TCP + File-IPC + strict-firewall auto-fallback verified")


def test_5_mcp_stdio_and_http_e2e():
    with tempfile.TemporaryDirectory(prefix="nx2414_mcp_") as ipc_dir:
        bridge = MockNx2414TcBridge(ipc_dir, enable_tcp=False)
        bridge.start()
        try:
            # 5a. MCP stdio subprocess over File-IPC with --profile teamcenter
            proc = subprocess.Popen(
                [
                    sys.executable,
                    os.path.join(ROOT, "server.py"),
                    "--profile",
                    "teamcenter",
                    "--transport",
                    "file_ipc",
                    "--ipc-dir",
                    ipc_dir,
                    "--no-auto-launch",
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=ROOT,
            )

            def rpc(msg):
                proc.stdin.write((json.dumps(msg) + "\n").encode("utf-8"))
                proc.stdin.flush()
                line = proc.stdout.readline().decode("utf-8")
                return json.loads(line)

            try:
                init_r = rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}})
                assert init_r["result"]["serverInfo"]["name"] == "nx2414-mcp"

                list_r = rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
                tnames = {t["name"] for t in list_r["result"]["tools"]}
                assert "nx_tc_status" in tnames and "nx_tc_create_item" in tnames
                assert len(tnames) == len(get_tools_for_profile("teamcenter"))

                res_r = rpc({"jsonrpc": "2.0", "id": 3, "method": "resources/read", "params": {"uri": "nx://teamcenter/status"}})
                tc_doc = json.loads(res_r["result"]["contents"][0]["text"])
                assert tc_doc["is_teamcenter_managed"] is True

                pr_r = rpc({"jsonrpc": "2.0", "id": 4, "method": "prompts/get", "params": {"name": "teamcenter_edit_workflow", "arguments": {"item_id": "001234"}}})
                assert "001234" in pr_r["result"]["messages"][0]["content"]["text"]

                # Test @DB/ auto-formatting in nx_open_part and nx_assembly_add_component
                open_r = rpc({
                    "jsonrpc": "2.0", "id": 5, "method": "tools/call",
                    "params": {"name": "nx_open_part", "arguments": {"item_id": "004321", "revision": "C"}},
                })
                open_payload = json.loads(open_r["result"]["content"][0]["text"])
                assert open_payload["ok"] and open_payload["full_path"] == "@DB/004321/C"

                assy_r = rpc({
                    "jsonrpc": "2.0", "id": 6, "method": "tools/call",
                    "params": {"name": "nx_assembly_add_component", "arguments": {"item_id": "008888", "revision": "B"}},
                })
                assy_payload = json.loads(assy_r["result"]["content"][0]["text"])
                assert assy_payload["ok"] and assy_payload["part_path"] == "@DB/008888/B"
            finally:
                proc.stdin.close()
                proc.wait(timeout=5)

            # 5b. MCP HTTP server check
            s = socket.socket()
            s.bind(("127.0.0.1", 0))
            http_port = s.getsockname()[1]
            s.close()

            http_proc = subprocess.Popen(
                [
                    sys.executable,
                    os.path.join(ROOT, "server.py"),
                    "--http",
                    "--port",
                    str(http_port),
                    "--profile",
                    "core",
                    "--transport",
                    "file_ipc",
                    "--ipc-dir",
                    ipc_dir,
                    "--no-auto-launch",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=ROOT,
            )
            try:
                base = "http://127.0.0.1:%d" % http_port
                health = None
                for _ in range(30):
                    try:
                        with urllib.request.urlopen(base + "/health", timeout=1) as resp:
                            health = json.loads(resp.read().decode("utf-8"))
                            break
                    except Exception:
                        time.sleep(0.1)
                assert health is not None and health["profile"] == "core" and health["nx_connected"] is True

                with urllib.request.urlopen(base + "/tools", timeout=2) as resp:
                    tools_obj = json.loads(resp.read().decode("utf-8"))
                assert len(tools_obj["tools"]) == len(get_tools_for_profile("core"))
            finally:
                http_proc.terminate()
                http_proc.wait(timeout=5)

            # 5c. CLI tc-status & stop-bridge over File-IPC
            cli_out = subprocess.check_output(
                [sys.executable, os.path.join(ROOT, "cli.py"), "--transport", "file_ipc", "--ipc-dir", ipc_dir, "tc-status"],
                cwd=ROOT,
            ).decode("utf-8")
            assert '"item_id": "001234"' in cli_out

            stop_out = subprocess.check_output(
                [sys.executable, os.path.join(ROOT, "cli.py"), "--transport", "file_ipc", "--ipc-dir", ipc_dir, "stop-bridge"],
                cwd=ROOT,
            ).decode("utf-8")
            assert '"ok": true' in stop_out
            assert not bridge.running, "stop-bridge should have stopped mock bridge cleanly"
        finally:
            bridge.stop()

    print("[PASS] 5. End-to-end MCP stdio, MCP HTTP, @DB/ formatting, resources, prompts & CLI verified")


if __name__ == "__main__":
    test_1_py_compile_and_stdlib_only()
    test_2_action_parity()
    test_3_profiles_and_tc_config()
    test_4_dual_transport_and_firewall_fallback()
    test_5_mcp_stdio_and_http_e2e()
    print("\nALL 5 NX 2414 + TEAMCENTER OFFLINE VERIFICATION SUITES PASSED!")
