"""Dual-transport (Loopback TCP + Firewall-Proof File-IPC) client for NX 2412/2414 & Teamcenter.

Supports attaching seamlessly to:
  1. Compiled native .NET 8 / .NET 4.8 startup bridge (NxMcpBridge.dll), OR
  2. Zero-license, zero-signing pure-Python NX Journal bridge (bridge/nx_mcp_journal_bridge.py)
     running inside an already-authenticated Teamcenter-managed NX session!
"""

import json
import os
import socket
import subprocess
import sys
import time
import uuid

from . import config


class NxBridgeError(RuntimeError):
    """Raised when the NX bridge cannot be reached or returns an error."""


class NxBridgeClient:
    """Thread-safe, pure-stdlib client supporting both TCP and File-IPC transports."""

    def __init__(
        self,
        host=None,
        port=None,
        timeout=None,
        auto_launch=None,
        transport=None,
        ipc_dir=None,
    ):
        self.host = host or config.get_bridge_host()
        self.port = port or config.get_bridge_port()
        self.timeout = timeout if timeout is not None else config.get_command_timeout()
        self.auto_launch = config.get_auto_launch() if auto_launch is None else bool(auto_launch)
        self.transport = (transport or config.get_transport_mode()).lower()
        self.ipc_dir = ipc_dir or config.get_ipc_dir()
        self._nx_proc = None
        self._active_transport = None

    def active_transport(self):
        return self._active_transport or self.transport

    def _is_tcp_alive(self, timeout=1.0):
        try:
            resp = self._send_tcp({"action": "ping", "params": {}}, timeout=timeout)
            return bool(resp.get("ok"))
        except Exception:
            return False

    def _is_file_ipc_alive(self, timeout=1.5):
        hb_path = os.path.join(self.ipc_dir, "bridge_heartbeat.json")
        if os.path.isfile(hb_path):
            try:
                age = time.time() - os.path.getmtime(hb_path)
                if age < 15.0:
                    resp = self._send_file_ipc({"action": "ping", "params": {}}, timeout=timeout)
                    return bool(resp.get("ok"))
            except Exception:
                return False
        return False

    def is_alive(self, timeout=1.5):
        """Return True if ANY configured NX bridge (TCP or File-IPC) responds to ping."""
        if self.transport in ("auto", "tcp"):
            if self._is_tcp_alive(timeout=timeout):
                self._active_transport = "tcp"
                return True
        if self.transport in ("auto", "file_ipc"):
            if self._is_file_ipc_alive(timeout=timeout):
                self._active_transport = "file_ipc"
                return True
        return False

    def ensure_bridge_built(self):
        """Compile NxMcpBridge.dll automatically if missing or outdated."""
        build_script = os.path.join(config.PROJECT_DIR, "build_bridge.py")
        if os.path.isfile(build_script):
            if config.PROJECT_DIR not in sys.path:
                sys.path.insert(0, config.PROJECT_DIR)
            import build_bridge
            build_bridge.build(force=False, quiet=True)

    def launch_nx(self, wait_timeout=60.0):
        """Attach to an active NX session or launch native NX with the MCP startup bridge."""
        if self.is_alive(timeout=1.5):
            status = self.call("status", {}, timeout=5.0)
            status["launched_new_instance"] = False
            status["transport"] = self._active_transport
            return status

        if config.is_teamcenter_env() and not self.auto_launch:
            raise NxBridgeError(
                "Teamcenter environment detected and no live NX bridge is running yet. "
                "Open NX 2412/2414 via Teamcenter (Active Workspace / Rich Client), then start the "
                "zero-license Python bridge via Menu -> Tools -> Automation -> Journal -> Play (Alt+F8): "
                "%s (or deploy signed NxMcpBridge.dll in UGII_USER_DIR\\startup)."
                % config.JOURNAL_BRIDGE_PY
            )

        self.ensure_bridge_built()
        ugraf = config.get_ugraf_path()
        if not os.path.isfile(ugraf):
            raise NxBridgeError("Siemens NX executable not found at: %s" % ugraf)

        env = os.environ.copy()
        env["UGII_USER_DIR"] = config.NX_STARTUP_DIR
        env["NX_MCP_PORT"] = str(self.port)
        env["NX_MCP_IPC_DIR"] = self.ipc_dir

        creationflags = 0
        if os.name == "nt":
            creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

        self._nx_proc = subprocess.Popen(
            [ugraf, "-nx"],
            cwd=config.get_ugii_dir(),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
        )

        deadline = time.monotonic() + float(wait_timeout)
        last_err = None
        while time.monotonic() < deadline:
            if self._nx_proc.poll() is not None:
                raise NxBridgeError(
                    "NX exited prematurely with code %s." % self._nx_proc.returncode
                )
            try:
                if self.is_alive(timeout=2.0):
                    resp = self.call("status", {}, timeout=5.0)
                    resp["launched_new_instance"] = True
                    resp["nx_pid"] = self._nx_proc.pid
                    resp["transport"] = self._active_transport
                    return resp
            except Exception as exc:
                last_err = exc
            time.sleep(0.5)

        raise NxBridgeError(
            "Timed out waiting %.0fs for NX MCP bridge (%s:%d / %s) (%s)"
            % (wait_timeout, self.host, self.port, self.ipc_dir, last_err)
        )

    def call(self, action, params=None, timeout=None):
        """Send a CAD/PDM command to the live NX bridge over TCP or File-IPC."""
        payload = {"action": action, "params": params or {}}
        req_timeout = timeout if timeout is not None else self.timeout

        # 1. Explicit File-IPC mode
        if self.transport == "file_ipc":
            self._active_transport = "file_ipc"
            return self._send_file_ipc(payload, timeout=req_timeout)

        # 2. Try TCP first (preferred for sub-30ms latency)
        tcp_err = None
        if self.transport in ("auto", "tcp"):
            try:
                resp = self._send_tcp(payload, timeout=req_timeout)
                self._active_transport = "tcp"
                return resp
            except (ConnectionRefusedError, OSError) as exc:
                tcp_err = exc

        # 3. Fallback to File-IPC in 'auto' mode (handles corporate firewalls blocking localhost TCP!)
        if self.transport == "auto":
            if self._is_file_ipc_alive(timeout=2.0):
                self._active_transport = "file_ipc"
                return self._send_file_ipc(payload, timeout=req_timeout)

        # 4. Auto-launch if enabled (unmanaged/native workstations)
        if self.auto_launch and action != "status":
            self.launch_nx()
            if self._active_transport == "file_ipc":
                return self._send_file_ipc(payload, timeout=req_timeout)
            return self._send_tcp(payload, timeout=req_timeout)

        raise NxBridgeError(
            "Cannot connect to NX bridge (TCP %s:%d failed: %s; File-IPC dir: %s). "
            "In Teamcenter mode, open NX via Teamcenter and run bridge\\nx_mcp_journal_bridge.py via Alt+F8, "
            "or in native mode call nx_launch."
            % (self.host, self.port, tcp_err, self.ipc_dir)
        )

    def _send_tcp(self, payload, timeout):
        raw = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        sock = socket.create_connection((self.host, self.port), timeout=timeout)
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.settimeout(timeout)
            sock.sendall(raw)

            chunks = []
            while True:
                data = sock.recv(65536)
                if not data:
                    break
                chunks.append(data)
                if b"\n" in data:
                    break
        finally:
            sock.close()

        text = b"".join(chunks).decode("utf-8-sig").strip()
        if not text:
            raise NxBridgeError("Empty response from NX TCP bridge.")
        return json.loads(text)

    def _send_file_ipc(self, payload, timeout):
        """Atomic zero-socket File-IPC round-trip (works even when all sockets are blocked)."""
        req_dir = os.path.join(self.ipc_dir, "requests")
        res_dir = os.path.join(self.ipc_dir, "responses")
        os.makedirs(req_dir, exist_ok=True)
        os.makedirs(res_dir, exist_ok=True)

        req_id = uuid.uuid4().hex
        envelope = {"id": req_id, "action": payload["action"], "params": payload.get("params", {})}

        tmp_req = os.path.join(req_dir, "%s.tmp" % req_id)
        final_req = os.path.join(req_dir, "%s.json" % req_id)
        final_res = os.path.join(res_dir, "%s.json" % req_id)

        with open(tmp_req, "w", encoding="utf-8") as f:
            json.dump(envelope, f, ensure_ascii=False)
        os.replace(tmp_req, final_req)

        deadline = time.monotonic() + float(timeout)
        while time.monotonic() < deadline:
            if os.path.isfile(final_res):
                try:
                    with open(final_res, "r", encoding="utf-8-sig") as f:
                        data = json.load(f)
                    try:
                        os.remove(final_res)
                    except OSError:
                        pass
                    return data
                except (json.JSONDecodeError, PermissionError, OSError):
                    time.sleep(0.02)
                    continue
            time.sleep(0.02)

        # Clean up stale request file on timeout
        try:
            if os.path.isfile(final_req):
                os.remove(final_req)
        except OSError:
            pass
        raise NxBridgeError("Timed out waiting %.1fs for File-IPC response in %s" % (timeout, self.ipc_dir))
