"""Configuration and Siemens NX 11.0 path discovery (pure stdlib)."""

import os


PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = os.path.dirname(PACKAGE_DIR)
NX_STARTUP_DIR = os.path.join(PROJECT_DIR, "nx_startup")
BRIDGE_DLL = os.path.join(NX_STARTUP_DIR, "startup", "NxMcpBridge.dll")


def get_nx_base_dir():
    candidates = [
        os.environ.get("UGII_BASE_DIR", ""),
        r"C:\Program Files\Siemens\NX 11.0",
    ]
    for path in candidates:
        if path and os.path.isdir(os.path.join(path, "NXBIN")):
            return path
    return r"C:\Program Files\Siemens\NX 11.0"


def get_ugraf_path():
    return os.path.join(get_nx_base_dir(), "NXBIN", "ugraf.exe")


def get_ugii_dir():
    return os.path.join(get_nx_base_dir(), "UGII")


def get_bridge_host():
    return os.environ.get("NX_MCP_HOST", "127.0.0.1")


def get_bridge_port():
    raw = os.environ.get("NX_MCP_PORT", "19876")
    try:
        port = int(raw)
        if 1 <= port <= 65535:
            return port
    except ValueError:
        pass
    return 19876


def get_auto_launch():
    val = os.environ.get("NX_MCP_AUTO_LAUNCH", "1").strip().lower()
    return val not in ("0", "false", "no", "off")


def get_command_timeout():
    try:
        return float(os.environ.get("NX_MCP_TIMEOUT", "60"))
    except ValueError:
        return 60.0
