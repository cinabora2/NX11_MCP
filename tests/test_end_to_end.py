#!/usr/bin/env python3
"""End-to-end automated verification of nx_mcp over real MCP stdio + live NX 11.0."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER_PY = os.path.join(PROJECT_DIR, "server.py")


class StdioMcpClient:
    def __init__(self):
        self.proc = subprocess.Popen(
            [sys.executable, SERVER_PY],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self._id = 0

    def rpc(self, method, params=None):
        self._id += 1
        req = {"jsonrpc": "2.0", "id": self._id, "method": method}
        if params is not None:
            req["params"] = params
        raw = (json.dumps(req) + "\n").encode("utf-8")
        self.proc.stdin.write(raw)
        self.proc.stdin.flush()
        line = self.proc.stdout.readline().decode("utf-8").strip()
        if not line:
            err = self.proc.stderr.read().decode("utf-8", errors="replace")
            raise RuntimeError("MCP server closed stdout. stderr:\n" + err)
        resp = json.loads(line)
        if "error" in resp:
            raise RuntimeError("JSON-RPC error: %s" % resp["error"])
        return resp["result"]

    def call_tool(self, name, arguments=None):
        t0 = time.perf_counter()
        res = self.rpc("tools/call", {"name": name, "arguments": arguments or {}})
        ms = round((time.perf_counter() - t0) * 1000.0, 1)
        data = json.loads(res["content"][0]["text"])
        return ms, res.get("isError", False), data

    def close(self):
        try:
            self.proc.stdin.close()
        except Exception:
            pass
        self.proc.terminate()
        try:
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()


def assert_ok(label, ms, is_err, data):
    status = "PASS" if (not is_err and data.get("ok")) else "FAIL"
    print("[%s] %-32s (%6.1f ms) -> %s" % (status, label, ms, json.dumps(data, ensure_ascii=False)[:140]))
    if status != "PASS":
        raise AssertionError("%s failed: %s" % (label, json.dumps(data, indent=2)))


def test_http_transport():
    http_proc = subprocess.Popen(
        [sys.executable, SERVER_PY, "--http", "--port", "18765", "--no-auto-launch"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        time.sleep(0.8)
        with urllib.request.urlopen("http://127.0.0.1:18765/health", timeout=5) as r:
            health = json.loads(r.read().decode("utf-8"))
        assert health["tools_count"] >= 28, health
        with urllib.request.urlopen("http://127.0.0.1:18765/tools", timeout=5) as r:
            tools_obj = json.loads(r.read().decode("utf-8"))
        assert len(tools_obj["tools"]) == health["tools_count"]

        req = urllib.request.Request(
            "http://127.0.0.1:18765/mcp",
            data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            pong = json.loads(r.read().decode("utf-8"))
        assert pong["result"] == {}, pong
        print("[PASS] HTTP MCP transport (/health, /tools, POST /mcp)")
    finally:
        http_proc.terminate()
        try:
            http_proc.wait(timeout=3)
        except Exception:
            http_proc.kill()


def main():
    tmp_dir = tempfile.mkdtemp(prefix="nx_mcp_e2e_")
    print("Temp E2E directory:", tmp_dir)
    nx_pid_launched = None
    client = StdioMcpClient()

    try:
        # 1. MCP Protocol handshake
        init = client.rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "e2e", "version": "1.0"}})
        assert init["serverInfo"]["name"] == "nx11-mcp"
        tools = client.rpc("tools/list")["tools"]
        res_list = client.rpc("resources/list")["resources"]
        prompts = client.rpc("prompts/list")["prompts"]
        print("[PASS] MCP handshake: %d tools, %d resources, %d prompts" % (len(tools), len(res_list), len(prompts)))

        # 2. HTTP transport sanity check
        test_http_transport()

        # 3. Launch live NX 11.0
        ms, is_err, data = client.call_tool("nx_launch", {"wait_timeout": 50})
        assert_ok("nx_launch", ms, is_err, data)
        if data.get("launched_new_instance"):
            nx_pid_launched = data.get("nx_pid")

        # 4. Status + resource read
        ms, is_err, data = client.call_tool("nx_status")
        assert_ok("nx_status", ms, is_err, data)
        res_read = client.rpc("resources/read", {"uri": "nx://session/status"})
        assert "nx_version" in res_read["contents"][0]["text"]
        print("[PASS] resources/read(nx://session/status)")

        # 5. Open existing user part read-only (if present)
        sample_prt = r"C:\Users\Cinab\Desktop\Projeler\Copluk\deneme.prt"
        if os.path.isfile(sample_prt):
            ms, is_err, data = client.call_tool("nx_open_part", {"path": sample_prt})
            assert_ok("nx_open_part(deneme.prt)", ms, is_err, data)
            ms, is_err, data = client.call_tool("nx_inspect_part")
            assert_ok("nx_inspect_part(deneme)", ms, is_err, data)
            ms, is_err, data = client.call_tool("nx_close_part", {"save": False})
            assert_ok("nx_close_part(deneme)", ms, is_err, data)

        # 6. Create brand-new parametric part
        prt_path = os.path.join(tmp_dir, "bracket_e2e.prt")
        ms, is_err, data = client.call_tool("nx_new_part", {"path": prt_path, "units": "mm"})
        assert_ok("nx_new_part", ms, is_err, data)

        # 7. Parametric expressions
        ms, is_err, data = client.call_tool("nx_set_expression", {"expressions": {"base_len": 100, "base_wid": 60, "base_h": 20}})
        assert_ok("nx_set_expression(create)", ms, is_err, data)
        ms, is_err, data = client.call_tool("nx_list_expressions", {"prefix": "base_"})
        assert_ok("nx_list_expressions", ms, is_err, data)
        assert data["count"] == 3

        # 8. Parametric Block + Cylinder + Hole + EdgeBlend + Chamfer
        ms, is_err, data = client.call_tool("nx_create_block", {"origin": [0, 0, 0], "length": "base_len", "width": "base_wid", "height": "base_h"})
        assert_ok("nx_create_block", ms, is_err, data)

        ms, is_err, data = client.call_tool("nx_create_cylinder", {"origin": [50, 30, 20], "axis": [0, 0, 1], "diameter": 30, "height": 25, "boolean": "unite"})
        assert_ok("nx_create_cylinder(unite)", ms, is_err, data)

        ms, is_err, data = client.call_tool("nx_create_hole", {"position": [50, 30, 45], "direction": [0, 0, -1], "diameter": 12, "through_all": True, "counterbore_diameter": 20, "counterbore_depth": 6})
        assert_ok("nx_create_hole(cbore)", ms, is_err, data)

        ms, is_err, data = client.call_tool("nx_inspect_body_topology", {"body_index": 0, "limit": 30})
        assert_ok("nx_inspect_body_topology", ms, is_err, data)

        ms, is_err, data = client.call_tool("nx_edge_blend", {"body_index": 0, "radius": 4, "edge_filter": "vertical"})
        assert_ok("nx_edge_blend(vertical)", ms, is_err, data)

        ms, is_err, data = client.call_tool("nx_chamfer", {"body_index": 0, "distance": 1.5, "edge_filter": "bottom"})
        assert_ok("nx_chamfer(bottom)", ms, is_err, data)

        # 9. Update parametric expression and verify regeneration!
        ms, is_err, data = client.call_tool("nx_set_expression", {"name": "base_len", "value": 120})
        assert_ok("nx_set_expression(update)", ms, is_err, data)
        assert data["update_errors"] == 0

        # 10. Mass properties
        ms, is_err, data = client.call_tool("nx_measure_mass_properties", {"density_kg_m3": 7850})
        assert_ok("nx_measure_mass_properties", ms, is_err, data)
        assert data["volume"] > 100000 and data["mass_kg"] > 0.5

        # 11. View control + live screenshot
        png_path = os.path.join(tmp_dir, "bracket_preview.png")
        ms, is_err, data = client.call_tool("nx_view_control", {"orient": "isometric", "style": "shaded_with_edges", "fit": True, "screenshot_path": png_path})
        assert_ok("nx_view_control(screenshot)", ms, is_err, data)
        assert data.get("screenshot_exists") and data.get("screenshot_bytes", 0) > 1000

        # 12. Save + Export STL, STEP, Parasolid
        ms, is_err, data = client.call_tool("nx_save_part")
        assert_ok("nx_save_part", ms, is_err, data)

        stl_path = os.path.join(tmp_dir, "bracket.stl")
        ms, is_err, data = client.call_tool("nx_export", {"format": "stl", "output_path": stl_path})
        assert_ok("nx_export(stl)", ms, is_err, data)
        assert data["size_bytes"] > 1000

        xt_path = os.path.join(tmp_dir, "bracket.x_t")
        ms, is_err, data = client.call_tool("nx_export", {"format": "parasolid", "output_path": xt_path})
        assert_ok("nx_export(parasolid)", ms, is_err, data)
        assert data["size_bytes"] > 500

        stp_path = os.path.join(tmp_dir, "bracket.stp")
        ms, is_err, data = client.call_tool("nx_export", {"format": "step", "output_path": stp_path})
        assert_ok("nx_export(step)", ms, is_err, data)
        assert data["size_bytes"] > 500

        # 13. Sketch + Extrude + Revolve + Shell + Cone + Sphere + Boolean + Transform + Python exec
        prt2 = os.path.join(tmp_dir, "advanced_e2e.prt")
        ms, is_err, data = client.call_tool("nx_new_part", {"path": prt2, "units": "mm"})
        assert_ok("nx_new_part(advanced)", ms, is_err, data)

        ms, is_err, data = client.call_tool("nx_create_sketch", {
            "name": "SK_HEX",
            "plane": "XY",
            "entities": [{"type": "polygon", "cx": 0, "cy": 0, "radius": 25, "sides": 6}],
        })
        assert_ok("nx_create_sketch(polygon)", ms, is_err, data)

        ms, is_err, data = client.call_tool("nx_extrude", {"sketch_name": "SK_HEX", "end_distance": 30, "draft_angle": 2})
        assert_ok("nx_extrude(draft)", ms, is_err, data)

        ms, is_err, data = client.call_tool("nx_shell", {"body_index": 0, "thickness": 2.5, "face_filter": "top"})
        assert_ok("nx_shell(top)", ms, is_err, data)

        # Revolve test
        ms, is_err, data = client.call_tool("nx_create_sketch", {
            "name": "SK_REV",
            "plane": "XZ",
            "entities": [{"type": "rectangle", "x": 45, "y": 0, "width": 10, "height": 20}],
        })
        assert_ok("nx_create_sketch(rev)", ms, is_err, data)

        ms, is_err, data = client.call_tool("nx_revolve", {"sketch_name": "SK_REV", "axis_origin": [0, 0, 0], "axis_preset": "Z", "start_angle": 0, "end_angle": 270})
        assert_ok("nx_revolve(270deg)", ms, is_err, data)

        # Cone, Sphere, Boolean, Transform
        ms, is_err, data = client.call_tool("nx_create_cone", {"origin": [100, 0, 0], "base_diameter": 24, "top_diameter": 10, "height": 30})
        assert_ok("nx_create_cone", ms, is_err, data)

        ms, is_err, data = client.call_tool("nx_create_sphere", {"center": [100, 0, 30], "diameter": 16, "boolean": "create"})
        assert_ok("nx_create_sphere", ms, is_err, data)

        ms, is_err, data = client.call_tool("nx_boolean", {"operation": "unite", "target_body_index": 2, "tool_body_indices": [3]})
        assert_ok("nx_boolean(unite)", ms, is_err, data)

        ms, is_err, data = client.call_tool("nx_transform_body", {"body_index": 2, "mode": "linear_pattern", "delta": [40, 0, 0], "copies": 2})
        assert_ok("nx_transform_body(pattern)", ms, is_err, data)

        ms, is_err, data = client.call_tool("nx_transform_body", {"body_index": 2, "mode": "mirror", "plane_origin": [0, 40, 0], "plane_normal": [0, 1, 0]})
        assert_ok("nx_transform_body(mirror)", ms, is_err, data)

        # Import Parasolid + Add Assembly Component
        ms, is_err, data = client.call_tool("nx_import", {"input_path": xt_path})
        assert_ok("nx_import(parasolid)", ms, is_err, data)

        ms, is_err, data = client.call_tool("nx_import", {"input_path": prt_path, "position": [0, -100, 0], "component_name": "BRACKET_COMP"})
        assert_ok("nx_import(component)", ms, is_err, data)

        # Live Python 3.4 NXOpen execution inside NX 11.0!
        ms, is_err, data = client.call_tool("nx_run_nxopen_python", {
            "code": "print('hello from NX11'); result = {'part': work_part.Name, 'bodies': len(list(work_part.Bodies))}"
        })
        assert_ok("nx_run_nxopen_python", ms, is_err, data)
        assert "hello from NX11" in data.get("stdout", "")

        # Undo + Manage Feature + Close All
        ms, is_err, data = client.call_tool("nx_undo", {"steps": 1})
        assert_ok("nx_undo", ms, is_err, data)

        ms, is_err, data = client.call_tool("nx_close_part", {"all": True, "save": False})
        assert_ok("nx_close_part(all)", ms, is_err, data)

        # Latency benchmark (15 calls over full MCP stdio -> TCP -> NX 11.0 UI thread!)
        latencies = []
        for _ in range(15):
            ms, is_err, data = client.call_tool("nx_status")
            assert not is_err and data.get("ok")
            latencies.append(ms)
        latencies.sort()
        print(
            "\n=== E2E BENCHMARK (Full MCP stdio -> TCP -> Live NX 11.0 UI Thread) ===\n"
            "15 calls: avg=%.2f ms, p50=%.2f ms, min=%.2f ms, max=%.2f ms"
            % (sum(latencies) / len(latencies), latencies[len(latencies) // 2], latencies[0], latencies[-1])
        )
        print("\nALL END-TO-END TESTS PASSED!")

    finally:
        client.close()
        if nx_pid_launched:
            subprocess.run(["taskkill", "/F", "/PID", str(nx_pid_launched)], capture_output=True)
            print("Closed test NX 11.0 instance PID=%s" % nx_pid_launched)
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
