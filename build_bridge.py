"""Smart dual-runtime builder for the Siemens NX 2412/2414 & NX 11+ live bridge.

Auto-detects:
  - .NET 8 (NX 2412/2414 `NXBIN\\managed_core` + `dotnet build bridge/NxMcpBridge.csproj`)
  - .NET Framework 4.x (`NXBIN\\managed` + built-in Windows 64-bit `csc.exe`)
  - Optional official Siemens DLL signing via `--sign` (`%UGII_BASE_DIR%\\NXBIN\\SignDotNet.exe`)

Note for locked-down Teamcenter workstations without an NXOpen Author license:
  You do NOT need to compile or sign any DLL — run the zero-license pure-Python
  journal bridge (`bridge/nx_mcp_journal_bridge.py`) via NX Tools -> Journal -> Play (Alt+F8).
"""

import glob
import os
import shutil
import subprocess
import sys


PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
BRIDGE_CS = os.path.join(PROJECT_DIR, "bridge", "NxMcpBridge.cs")
BRIDGE_CSPROJ = os.path.join(PROJECT_DIR, "bridge", "NxMcpBridge.csproj")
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
    raise FileNotFoundError(r"64-bit .NET Framework csc.exe not found.")


def find_nx_base():
    env_base = os.environ.get("UGII_BASE_DIR", "").strip()
    if env_base and os.path.isdir(os.path.join(env_base, "NXBIN")):
        return env_base
    candidates = [
        r"C:\Program Files\Siemens\NX2414",
        r"C:\Program Files\Siemens\NX2412",
        r"C:\Program Files\Siemens\NX 2414",
        r"C:\Program Files\Siemens\NX 2412",
        r"C:\Program Files\Siemens\NX2406",
        r"C:\Program Files\Siemens\NX 11.0",
    ] + sorted(glob.glob(r"C:\Program Files\Siemens\NX*"), reverse=True)
    for base in candidates:
        if base and (
            os.path.isdir(os.path.join(base, "NXBIN", "managed_core"))
            or os.path.isdir(os.path.join(base, "NXBIN", "managed"))
        ):
            return base
    raise FileNotFoundError("Siemens NX installation not found. Set UGII_BASE_DIR.")


def detect_runtime_mode(nx_base, requested="auto"):
    """Return ('dotnet8', managed_dir) or ('netfx', managed_dir)."""
    core_dir = os.path.join(nx_base, "NXBIN", "managed_core")
    fx_dir = os.path.join(nx_base, "NXBIN", "managed")
    has_core = os.path.isfile(os.path.join(core_dir, "NXOpen.dll"))
    has_fx = os.path.isfile(os.path.join(fx_dir, "NXOpen.dll"))
    has_dotnet = shutil.which("dotnet") is not None

    if requested == "dotnet8":
        if not has_dotnet:
            raise FileNotFoundError("dotnet SDK CLI not found on PATH for .NET 8 build.")
        return "dotnet8", core_dir if has_core else fx_dir
    if requested == "netfx":
        return "netfx", fx_dir

    # Auto mode: prefer .NET 8 when NXBIN\managed_core + dotnet CLI are both available
    if has_core and has_dotnet:
        return "dotnet8", core_dir
    if has_fx:
        return "netfx", fx_dir
    if has_core and not has_dotnet:
        raise FileNotFoundError(
            "NX installation provides NXBIN\\managed_core (.NET 8) only, but 'dotnet' SDK is not on PATH. "
            "Install .NET 8 SDK or use the zero-compilation Python journal bridge: bridge\\nx_mcp_journal_bridge.py"
        )
    raise FileNotFoundError("Neither NXBIN\\managed nor NXBIN\\managed_core found under: " + nx_base)


def needs_rebuild(force=False):
    if force or not os.path.isfile(BRIDGE_DLL):
        return True
    return os.path.getmtime(BRIDGE_CS) > os.path.getmtime(BRIDGE_DLL)


def sign_dll(nx_base, dll_path, quiet=False):
    """Optionally sign NxMcpBridge.dll using Siemens's official SignDotNet.exe (requires NXOpen Author license)."""
    sign_exe = os.path.join(nx_base, "NXBIN", "SignDotNet.exe")
    if not os.path.isfile(sign_exe):
        raise FileNotFoundError("SignDotNet.exe not found at: " + sign_exe)
    proc = subprocess.run([sign_exe, dll_path], capture_output=True)
    if proc.returncode != 0:
        out_txt = (proc.stdout or b"").decode("utf-8", errors="replace")
        err_txt = (proc.stderr or b"").decode("utf-8", errors="replace")
        raise RuntimeError("SignDotNet.exe failed (check NXOpen Author license):\n" + (out_txt + "\n" + err_txt).strip())
    if not quiet:
        print("Signed NxMcpBridge.dll with SignDotNet.exe:", dll_path)


def build(force=False, quiet=False, runtime="auto", sign=False):
    os.makedirs(STARTUP_DIR, exist_ok=True)
    if os.path.isfile(BRIDGE_MEN):
        shutil.copy2(BRIDGE_MEN, TARGET_MEN)

    nx_base = find_nx_base()
    if not needs_rebuild(force=force):
        if not quiet:
            print("NxMcpBridge.dll is up to date:", BRIDGE_DLL)
        if sign:
            sign_dll(nx_base, BRIDGE_DLL, quiet=quiet)
        return BRIDGE_DLL

    mode, managed = detect_runtime_mode(nx_base, requested=runtime)

    if mode == "dotnet8":
        out_dir = os.path.join(PROJECT_DIR, "bridge", "bin_net8")
        cmd = [
            "dotnet", "build", BRIDGE_CSPROJ,
            "-c", "Release",
            "-o", out_dir,
            "-p:UGII_BASE_DIR=" + nx_base,
            "-p:NxManagedDir=" + managed,
        ]
        proc = subprocess.run(cmd, capture_output=True)
        if proc.returncode != 0:
            out_txt = (proc.stdout or b"").decode("utf-8", errors="replace")
            err_txt = (proc.stderr or b"").decode("utf-8", errors="replace")
            raise RuntimeError("dotnet build (.NET 8) failed:\n" + (out_txt + "\n" + err_txt).strip())
        built = os.path.join(out_dir, "NxMcpBridge.dll")
        shutil.copy2(built, BRIDGE_DLL)
        # Copy .deps.json if generated so .NET 8 host resolves framework cleanly
        deps = os.path.join(out_dir, "NxMcpBridge.deps.json")
        if os.path.isfile(deps):
            shutil.copy2(deps, os.path.join(STARTUP_DIR, "NxMcpBridge.deps.json"))
    else:
        csc = find_csc()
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
            raise RuntimeError("Failed to compile NxMcpBridge.cs (.NET Framework):\n" + (out_txt + "\n" + err_txt).strip())

    if sign:
        sign_dll(nx_base, BRIDGE_DLL, quiet=quiet)

    if not quiet:
        print("Compiled NxMcpBridge.dll (%s against %s) -> %s" % (mode, managed, BRIDGE_DLL))
    return BRIDGE_DLL


if __name__ == "__main__":
    force_flag = "--force" in sys.argv
    sign_flag = "--sign" in sys.argv
    rt = "auto"
    if "--dotnet8" in sys.argv:
        rt = "dotnet8"
    elif "--netfx" in sys.argv:
        rt = "netfx"
    try:
        build(force=force_flag, quiet=False, runtime=rt, sign=sign_flag)
    except Exception as exc:
        sys.stderr.write("ERROR: %s\n" % exc)
        sys.exit(1)
