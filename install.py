#!/usr/bin/env python3
"""Cross-platform installer entry point for Dual-Plane Agent OS.

Auto-detects Windows vs Linux/macOS and delegates to install.ps1 or install.sh.
On Linux hosts, enables --pack vm-ops automatically unless --no-vm-pack is passed.
"""

from __future__ import annotations

import argparse
import os
import pathlib
import platform
import shutil
import subprocess
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Cross-platform Dual-Plane Agent OS installer.")
    parser.add_argument("--target-home", default=None, help="Override target home directory.")
    parser.add_argument("--models", default=None, help="Preset name or path to custom models JSON preset.")
    parser.add_argument("--sync-models", action="store_true", help="Explicitly apply preset routing onto existing settings.json entries.")
    parser.add_argument("--no-vm-pack", action="store_true", help="Skip vm-ops pack on Linux.")
    parser.add_argument("--skip-tests", action="store_true", help="Skip post-install unittest check.")
    args = parser.parse_args(argv)

    repo = pathlib.Path(__file__).resolve().parent
    system = platform.system().lower()
    env = dict(os.environ)
    env["AGENT_OS_PYTHON"] = sys.executable

    if system == "windows":
        shell = shutil.which("pwsh") or shutil.which("powershell")
        if not shell:
            print("ERROR: Neither pwsh nor powershell found on PATH.", file=sys.stderr)
            return 1
        cmd = [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(repo / "install.ps1"), "-PythonExe", sys.executable]
        if args.target_home:
            cmd += ["-TargetHome", args.target_home]
        if args.models:
            cmd += ["-Models", args.models]
        if args.sync_models:
            cmd += ["-SyncModels"]
    else:
        cmd = ["bash", str(repo / "install.sh")]
        if system == "linux" and not args.no_vm_pack:
            cmd += ["--pack", "vm-ops"]
        if args.target_home:
            cmd += ["--target-home", args.target_home]
        if args.models:
            cmd += ["--models", args.models]
        if args.sync_models:
            cmd += ["--sync-models"]

    rc = subprocess.run(cmd, env=env, check=False).returncode
    if rc != 0:
        return rc

    if not args.skip_tests:
        t_rc = subprocess.run(
            [sys.executable, "-m", "unittest", "discover", "-s", str(repo / "tests"), "-v"],
            check=False,
        ).returncode
        if t_rc != 0:
            return t_rc

    return 0


if __name__ == "__main__":
    sys.exit(main())
