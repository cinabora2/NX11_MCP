"""Configuration, Siemens NX 2412/2414 path discovery, and Teamcenter detection (pure stdlib)."""

import glob
import os


PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = os.path.dirname(PACKAGE_DIR)
NX_STARTUP_DIR = os.path.join(PROJECT_DIR, "nx_startup")
BRIDGE_DLL = os.path.join(NX_STARTUP_DIR, "startup", "NxMcpBridge.dll")
JOURNAL_BRIDGE_PY = os.path.join(PROJECT_DIR, "bridge", "nx_mcp_journal_bridge.py")


def get_nx_base_dir():
    """Auto-detect installed Siemens NX directory (UGII_BASE_DIR first, then NX2414/2412 -> older)."""
    env_base = os.environ.get("UGII_BASE_DIR", "").strip()
    if env_base and os.path.isdir(os.path.join(env_base, "NXBIN")):
        return env_base

    # Explicit modern Continuous Release + legacy candidates
    explicit = [
        r"C:\Program Files\Siemens\NX2414",
        r"C:\Program Files\Siemens\NX2412",
        r"C:\Program Files\Siemens\NX 2414",
        r"C:\Program Files\Siemens\NX 2412",
        r"C:\Program Files\Siemens\NX2406",
        r"C:\Program Files\Siemens\NX2312",
        r"C:\Program Files\Siemens\NX 11.0",
    ]
    for path in explicit:
        if os.path.isdir(os.path.join(path, "NXBIN")):
            return path

    # Glob any C:\Program Files\Siemens\NX* sorted descending (newest version first)
    found = sorted(glob.glob(r"C:\Program Files\Siemens\NX*"), reverse=True)
    for path in found:
        if os.path.isdir(os.path.join(path, "NXBIN")):
            return path

    return r"C:\Program Files\Siemens\NX2412"


def get_ugraf_path():
    return os.path.join(get_nx_base_dir(), "NXBIN", "ugraf.exe")


def get_ugii_dir():
    return os.path.join(get_nx_base_dir(), "UGII")


def is_teamcenter_env():
    """Heuristic check if workstation environment points to a Teamcenter-managed NX setup."""
    tc_vars = (
        "TC_ROOT",
        "TC_DATA",
        "FMS_HOME",
        "UGII_UGMGR_HTTP_URL",
        "UGII_UGMGR_COMMUNICATION",
        "TCCS_ENV_NAME",
    )
    return any(bool(os.environ.get(v, "").strip()) for v in tc_vars)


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


def get_transport_mode():
    """Transport between MCP server and NX bridge: 'auto', 'tcp', or 'file_ipc'."""
    val = os.environ.get("NX_MCP_TRANSPORT", "auto").strip().lower()
    if val in ("auto", "tcp", "file_ipc"):
        return val
    return "auto"


def get_ipc_dir():
    """Directory for zero-socket File-IPC mailbox (firewall-proof in corporate environments)."""
    env_dir = os.environ.get("NX_MCP_IPC_DIR", "").strip()
    if env_dir:
        return env_dir
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("TEMP") or os.path.expanduser("~")
    return os.path.join(base, "nx_mcp_ipc")


def get_tool_profile():
    """Local-LLM tool profile: 'full' (39), 'core' (14), 'modeling' (25), or 'teamcenter' (22)."""
    val = os.environ.get("NX_MCP_PROFILE", "full").strip().lower()
    if val in ("full", "core", "modeling", "teamcenter"):
        return val
    return "full"


def get_auto_launch():
    """Auto-launch unmanaged NX if disconnected. Defaults OFF in Teamcenter environments."""
    raw = os.environ.get("NX_MCP_AUTO_LAUNCH", "").strip().lower()
    if raw:
        return raw not in ("0", "false", "no", "off")
    # In Teamcenter workstations, users launch NX through Teamcenter Rich Client / Active Workspace
    return not is_teamcenter_env()


def get_command_timeout():
    try:
        return float(os.environ.get("NX_MCP_TIMEOUT", "90"))
    except ValueError:
        return 90.0
