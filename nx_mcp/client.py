"""Ultra-fast TCP JSON-RPC client and Siemens NX 11.0 process lifecycle manager."""

import json
import os
import socket
import subprocess
import sys
import time

from . import config


class NxBridgeError(RuntimeError):
    """Raised when the NX 11.0 bridge cannot be reached or returns an error."""


class NxBridgeClient:
    """Thread-safe, pure-stdlib client for the live NX 11.0 UI-thread bridge."""

    def __init__(self, host=None, port=None, timeout=None, auto_launch=None):
        self.host = host or config.get_bridge_host()
        self.port = port or config.get_bridge_port()
        self.timeout = timeout if timeout is not None else config.get_command_timeout()
        self.auto_launch = config.get_auto_launch() if auto_launch is None else bool(auto_launch)
        self._nx_proc = None

    def is_alive(self, timeout=1.5):
        """Return True if the NX 11.0 live bridge responds to ping."""
        try:
            resp = self._send_raw({"action": "ping", "params": {}}, timeout=timeout)
            return bool(resp.get("ok"))
        except Exception:
            return False

    def ensure_bridge_built(self):
        """Compile NxMcpBridge.dll automatically if missing or outdated."""
        build_script = os.path.join(config.PROJECT_DIR, "build_bridge.py")
        if os.path.isfile(build_script):
            # Import lazily to avoid overhead when already built
            if config.PROJECT_DIR not in sys.path:
                sys.path.insert(0, config.PROJECT_DIR)
            import build_bridge
            build_bridge.build(force=False, quiet=True)

    def launch_nx(self, wait_timeout=45.0):
        """Launch Siemens NX 11.0 with the MCP startup bridge and wait until ready."""
        if self.is_alive(timeout=1.5):
            status = self._send_raw({"action": "status", "params": {}}, timeout=5.0)
            status["launched_new_instance"] = False
            return status

        self.ensure_bridge_built()
        ugraf = config.get_ugraf_path()
        if not os.path.isfile(ugraf):
            raise NxBridgeError("Siemens NX 11.0 executable not found at: %s" % ugraf)

        env = os.environ.copy()
        env["UGII_USER_DIR"] = config.NX_STARTUP_DIR
        env["NX_MCP_PORT"] = str(self.port)

        creationflags = 0
        if os.name == "nt":
            # Detach console window; keep NX 11.0 GUI visible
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
                    "NX 11.0 exited prematurely with code %s." % self._nx_proc.returncode
                )
            try:
                resp = self._send_raw({"action": "status", "params": {}}, timeout=2.0)
                if resp.get("ok"):
                    resp["launched_new_instance"] = True
                    resp["nx_pid"] = self._nx_proc.pid
                    return resp
            except Exception as exc:
                last_err = exc
            time.sleep(0.4)

        raise NxBridgeError(
            "Timed out waiting %.0fs for NX 11.0 MCP bridge on %s:%d (%s)"
            % (wait_timeout, self.host, self.port, last_err)
        )

    def call(self, action, params=None, timeout=None):
        """Send a CAD command to NX 11.0. Auto-launches NX if enabled and not running."""
        payload = {"action": action, "params": params or {}}
        req_timeout = timeout if timeout is not None else self.timeout

        try:
            return self._send_raw(payload, timeout=req_timeout)
        except (ConnectionRefusedError, OSError) as exc:
            if self.auto_launch and action != "status":
                self.launch_nx()
                return self._send_raw(payload, timeout=req_timeout)
            raise NxBridgeError(
                "Cannot connect to NX 11.0 bridge at %s:%d (%s). "
                "Call nx_launch first or start NX 11.0 with nx_mcp enabled."
                % (self.host, self.port, exc)
            )

    def _send_raw(self, payload, timeout):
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
            raise NxBridgeError("Empty response from NX 11.0 bridge.")
        return json.loads(text)
