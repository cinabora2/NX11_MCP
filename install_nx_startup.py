#!/usr/bin/env python3
"""Optional helper to auto-load nx_mcp whenever you open NX 11.0 normally (e.g. Desktop icon).

Safely registers/unregisters the project's `nx_startup` directory in the file
pointed to by `UGII_CUSTOM_DIRECTORY_FILE` (preserving any existing entries such
as Ansys or other NX add-ins).

Usage:
    python install_nx_startup.py status
    python install_nx_startup.py install
    python install_nx_startup.py uninstall
"""

import argparse
import os
import sys

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
NX_STARTUP_DIR = os.path.join(PROJECT_DIR, "nx_startup")
if PROJECT_DIR not in sys.path:
    sys.path.insert(0, PROJECT_DIR)

import build_bridge


def get_custom_dirs_file():
    env_path = os.environ.get("UGII_CUSTOM_DIRECTORY_FILE")
    if env_path:
        return env_path
    return os.path.join(
        os.environ.get("UGII_BASE_DIR", r"C:\Program Files\Siemens\NX 11.0"),
        "UGII",
        "menus",
        "custom_dirs.dat",
    )


def read_lines(path):
    if not os.path.isfile(path):
        return []
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return [line.rstrip("\r\n") for line in f]


def is_installed(lines):
    target = os.path.normcase(os.path.normpath(NX_STARTUP_DIR))
    for line in lines:
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if os.path.normcase(os.path.normpath(s)) == target:
            return True
    return False


def main():
    p = argparse.ArgumentParser(description="Register/unregister nx_mcp auto-startup in NX 11.0.")
    p.add_argument("action", choices=["status", "install", "uninstall"])
    args = p.parse_args()

    cfg_file = get_custom_dirs_file()
    lines = read_lines(cfg_file)
    installed = is_installed(lines)

    if args.action == "status":
        print("UGII_CUSTOM_DIRECTORY_FILE:", cfg_file)
        print("nx_startup path           :", NX_STARTUP_DIR)
        print("Auto-load installed       :", installed)
        return

    if args.action == "install":
        build_bridge.build(force=False, quiet=False)
        if installed:
            print("Already registered in:", cfg_file)
            return
        os.makedirs(os.path.dirname(cfg_file), exist_ok=True)
        lines.append(NX_STARTUP_DIR)
        with open(cfg_file, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        print("Registered nx_startup in:", cfg_file)
        print("Next time you open NX 11.0 from the Desktop icon, NX MCP Bridge will start automatically.")
        return

    if args.action == "uninstall":
        if not installed:
            print("Not currently registered in:", cfg_file)
            return
        target = os.path.normcase(os.path.normpath(NX_STARTUP_DIR))
        new_lines = [
            l for l in lines
            if not (l.strip() and not l.strip().startswith("#") and os.path.normcase(os.path.normpath(l.strip())) == target)
        ]
        with open(cfg_file, "w", encoding="utf-8") as f:
            f.write(("\n".join(new_lines) + "\n") if new_lines else "")
        print("Removed nx_startup from:", cfg_file)


if __name__ == "__main__":
    main()
