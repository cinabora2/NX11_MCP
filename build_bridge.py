"""Auto-compiler for the native Siemens NX 11.0 live UI-thread bridge.

Uses Windows' built-in .NET Framework 64-bit C# compiler (csc.exe) and
NX 11.0's managed NXOpen assemblies — zero third-party tools required.
"""

import os
import shutil
import subprocess
import sys


PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
BRIDGE_CS = os.path.join(PROJECT_DIR, "bridge", "NxMcpBridge.cs")
BRIDGE_MEN = os.path.join(PROJECT_DIR, "bridge", "nx_mcp.men")
STARTUP_DIR = os.path.join(PROJECT_DIR, "nx_startup", "startup")
BRIDGE_DLL = os.path.join(STARTUP_DIR, "NxMcpBridge.dll")
TARGET_MEN = os.path.join(STARTUP_DIR, "nx_mcp.men")


def find_csc():
    candidates = [
        r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe",
        os.path.join(
            os.environ.get("WINDIR", r"C:\Windows"),
            "Microsoft.NET",
            "Framework64",
            "v4.0.30319",
            "csc.exe",
        ),
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    found = shutil.which("csc")
    if found:
        return found
    raise FileNotFoundError(
        "64-bit .NET Framework csc.exe not found. Expected at "
        r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
    )


def find_nx_base():
    candidates = [
        os.environ.get("UGII_BASE_DIR", ""),
        r"C:\Program Files\Siemens\NX 11.0",
    ]
    for base in candidates:
        if base and os.path.isdir(os.path.join(base, "NXBIN", "managed")):
            return base
    raise FileNotFoundError(
        "Siemens NX 11.0 installation not found. Set UGII_BASE_DIR."
    )


def needs_rebuild(force=False):
    if force or not os.path.isfile(BRIDGE_DLL):
        return True
    src_mtime = os.path.getmtime(BRIDGE_CS)
    dll_mtime = os.path.getmtime(BRIDGE_DLL)
    return src_mtime > dll_mtime


def build(force=False, quiet=False):
    os.makedirs(STARTUP_DIR, exist_ok=True)
    if os.path.isfile(BRIDGE_MEN):
        shutil.copy2(BRIDGE_MEN, TARGET_MEN)

    if not needs_rebuild(force=force):
        if not quiet:
            print("NxMcpBridge.dll is up to date:", BRIDGE_DLL)
        return BRIDGE_DLL

    csc = find_csc()
    nx_base = find_nx_base()
    managed = os.path.join(nx_base, "NXBIN", "managed")

    cmd = [
        csc,
        "/nologo",
        "/optimize+",
        "/target:library",
        "/platform:x64",
        "/out:" + BRIDGE_DLL,
        "/r:" + os.path.join(managed, "NXOpen.dll"),
        "/r:" + os.path.join(managed, "NXOpen.UF.dll"),
        "/r:" + os.path.join(managed, "NXOpen.Utilities.dll"),
        "/r:" + os.path.join(managed, "NXOpenUI.dll"),
        "/r:System.Windows.Forms.dll",
        "/r:System.Web.Extensions.dll",
        BRIDGE_CS,
    ]

    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0:
        out_txt = (proc.stdout or b"").decode("utf-8", errors="replace")
        err_txt = (proc.stderr or b"").decode("utf-8", errors="replace")
        msg = out_txt + "\n" + err_txt
        raise RuntimeError("Failed to compile NxMcpBridge.cs:\n" + msg.strip())

    if not quiet:
        print("Compiled NxMcpBridge.dll successfully:", BRIDGE_DLL)
    return BRIDGE_DLL


if __name__ == "__main__":
    force_flag = "--force" in sys.argv
    try:
        build(force=force_flag, quiet=False)
    except Exception as exc:
        sys.stderr.write("ERROR: %s\n" % exc)
        sys.exit(1)
