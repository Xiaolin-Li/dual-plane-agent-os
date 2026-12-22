#!/usr/bin/env python3
"""Cross-platform installer entry point for Dual-Plane Agent OS.

Auto-detects Windows vs Linux/macOS and delegates to install.ps1 or install.sh.
Fresh installations are Core only; add-ons and the Linux VM pack are opt-in.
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
    parser.add_argument("--adopt-legacy", action="store_true", help="Atomically upgrade untouched legacy presets to the target preset while preserving custom routing.")
    pack = parser.add_mutually_exclusive_group()
    pack.add_argument("--pack", choices=["vm-ops"], help="Install the Linux VM pack and its worker.")
    pack.add_argument("--no-vm-pack", action="store_true", help=argparse.SUPPRESS)  # former opt-out
    parser.add_argument("--with-optional", action="store_true", help="Install all optional tools.")
    parser.add_argument("--prune-optional", action="store_true", help="Remove optional tools instead of updating them.")
    parser.add_argument("--no-hooks", action="store_true", help="Leave session hook registration unchanged.")
    parser.add_argument("--prune-hooks", action="store_true", help="Remove only the unedited managed hook registration.")
    parser.add_argument("--dry-run", action="store_true", help="Print the native installer command without running it.")
    parser.add_argument("--skip-tests", action="store_true", help="Skip post-install unittest check.")
    args = parser.parse_args(argv)

    repo = pathlib.Path(__file__).resolve().parent
    system = platform.system().lower()
    env = dict(os.environ)
    env["AGENT_OS_PYTHON"] = sys.executable
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if args.pack and system != "linux":
        parser.error("--pack vm-ops requires Linux")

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
        elif args.adopt_legacy:
            cmd += ["-AdoptLegacy"]
        if args.with_optional:
            cmd += ["-WithOptional"]
        if args.prune_optional:
            cmd += ["-PruneOptional"]
    else:
        cmd = ["bash", str(repo / "install.sh")]
        if args.pack:
            cmd += ["--pack", args.pack]
        if args.target_home:
            cmd += ["--target-home", args.target_home]
        if args.models:
            cmd += ["--models", args.models]
        if args.sync_models:
            cmd += ["--sync-models"]
        elif args.adopt_legacy:
            cmd += ["--adopt-legacy"]
        if args.with_optional:
            cmd += ["--with-optional"]
        if args.prune_optional:
            cmd += ["--prune-optional"]

    if args.no_hooks:
        cmd += ["-NoHooks" if system == "windows" else "--no-hooks"]
    if args.prune_hooks:
        cmd += ["-PruneHooks" if system == "windows" else "--prune-hooks"]
    if args.dry_run:
        print(subprocess.list2cmdline(cmd))
        return 0
    rc = subprocess.run(cmd, env=env, check=False).returncode
    if rc != 0:
        return rc

    if not args.skip_tests:
        t_rc = subprocess.run(
            [sys.executable, "-B", "-m", "unittest", "discover", "-s", str(repo / "tests"), "-v"],
            env=env,
            check=False,
        ).returncode
        if t_rc != 0:
            return t_rc

    return 0


if __name__ == "__main__":
    sys.exit(main())
