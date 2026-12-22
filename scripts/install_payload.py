#!/usr/bin/env python3
"""Shared file manifest and upgrade rules for both native installers."""

import argparse
import hashlib
import json
import os
import shlex
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "core"
AGENTS = ("clean-verifier", "deep-builder", "editorial-designer", "source-scout")
SKILL_FILES = ("skills/human-grade-engineering/SKILL.md", "skills/human-grade-engineering/editorial-review.md")
ROOT_DOCS = ("AGENTS.md", "copilot-instructions-snippet.md")
CORE_FILES = (
    "verifiers/check_artifact.py", "verifiers/verify_html.py", "verifiers/verify_pr_scope.py",
    "verifiers/watch_delta.py", "contracts/artifact-schemas.json", "bin/set_models.py",
    "bin/sync_instructions.py", "bin/session_doctor.py", "bin/decision_view.py",
    "bin/witness.py", "bin/probe.py", "bin/dream.py", "bin/knowledge.py", "bin/agent_os.py",
    "hooks/guardrails.py", "launchers/launchers.sh", "launchers/launchers.ps1",
    "models.default.json", "models.gemini-forward.json", *ROOT_DOCS,
)
VM_FILES = ("README.md", "vm_preflight.sh", "run_background.sh")
# Exact SHA-256 digests of the release blobs and their CRLF checkouts.
RETIRED_OPTIONAL = {
    "bin/cockpit.py": {
        "674186be71f6d28443325dce6e95479122e7eb9f62e36439cb4cf63458684f44",
        "7016cca86ce3ee39044503670184bfa90a8191e1b502dbd9d59184f8c53c78c6",
    },
    "hooks/continuation_gate.py": {
        "e20e2f00657cfd0d228a685e1cb55ff730576ecad277c369871000af519ee54d",
        "f8ad25a9e78439ce87597004c7c989b771140a331bedeff65a3379cab5b32055",
    },
    "hooks/hooks.example.json": {
        "20da8a2f6cb42e912fb05e84deaaf29a6dc76f3ccb0d529e90daa4670aa55cf1",
        "bc76274da0ebd8586a0dc27c2e4051b2fd15b0331a12b1fb197cf5985ab70ba3",
    },
    "extensions/dual-plane-mission/extension.mjs": {
        "454d47ce27356642de793d2445cb46d09ba02718e4ef15dcbeac12ab5fde1ad3",
        "6a50ca23768ff4387878ad35e5602bbd70b4681c2f69333d79fd18dafc5a4410",
        "d1baae580340ae27a107676c38b49093a1b0d9aefe93894f09a5b36f267d98ac",
        "fa4bb72e907a627eff42605bcf1582b62c91bfb2bfee0b9f1fc32763d13f811f",
    },
}
RETIRED = {
    "core/models.split-eng.json": {
        "583deb1aa79512bb08f3f7885b4746baa18f3e9fdc1906c9516d9bbea278cfae",
        "848f1bdc412343dadea2c7d10facb2e3290535387ef4ba1c2e6569cbc81956d3",
    },
    "models.default.json": {
        "5ec63dd9a7783190305b6a7cd1bd73686afbd8683b9a99cc2083d56531a4f444",
        "6b92775995880b323f3959b2b4f34539e4667c40de09fb80d025c38e0d6719f9",
        "fdf8d9952baf80b052573ba5f5f769f7d0d25d57d400b254121430f37366ea5e",
        "9ee03c5786c511650f21d97cbcbfb661076fb3c5dbcbf3328c0c6da0f89739bc",
        "a7dd13fcd77389eded9e1f248bc839a62531800920196fa09fa4eb96032af52c",
        "bbe2a84be124ad2c6f595d432212e6fc65ff0c39439ccdea4ef7769c30dd4902",
    },
}


def copy(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dest)
    if sys.platform != "win32" and dest.suffix in {".py", ".sh"}:
        dest.chmod(dest.stat().st_mode | 0o111)


def retire_presets(app: Path) -> None:
    for name, hashes in RETIRED.items():
        target = app / name
        if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() in hashes:
            target.unlink()
            print(f"  [removed retired preset] {target}")


def atomic_write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
    try:
        tmp.write_bytes(data)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def register_hooks(app, cp, args):
    path = cp / "hooks/agent-os.json"
    if args.no_hooks and not args.prune_hooks:
        if path.exists():
            print(f"  [kept] Existing {path}; use --prune-hooks to remove a managed registration.")
        return
    # Keep proof of the exact installed bytes outside the CLI manifest. A lookalike
    # command or a user-edited timeout is not permission to overwrite/delete a file.
    key = hashlib.sha256(os.fsencode(os.path.normcase(str(cp.resolve())))).hexdigest()
    stamp = app / "state" / f"hooks-{key}.sha256"
    if path.is_symlink() or (path.exists() and not (
            path.is_file() and stamp.is_file() and
            stamp.read_bytes() == hashlib.sha256(path.read_bytes()).digest())):
        print(f"  [kept] User-owned hook file: {path}")
        return
    if args.prune_hooks:
        if path.exists():
            path.unlink()
            print(f"  [pruned] {path}")
        stamp.unlink(missing_ok=True)
        return

    sys.path.insert(0, str(CORE / "hooks"))
    from guardrails import HOOKS

    python, script = Path(sys.executable).absolute(), (app / "core/hooks/guardrails.py").resolve()
    def ps_quote(p):
        return "'" + str(p).replace("'", "''") + "'"

    hooks = {}
    for event, (action, matcher) in HOOKS.items():
        entry = {"type": "command", "timeoutSec": 5,
                 "powershell": f"& {ps_quote(python)} -B {ps_quote(script)} {action}",
                 "bash": shlex.join([python.as_posix(), "-B", script.as_posix(), action])}
        if matcher:
            entry["matcher"] = matcher
        hooks[event] = [entry]
    data = (json.dumps({"version": 1, "hooks": hooks}, indent=2) + "\n").encode()
    if not path.exists() or path.read_bytes() != data:
        stamp.parent.mkdir(parents=True, exist_ok=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, data)
        atomic_write(stamp, hashlib.sha256(data).digest())
        print(f"  [ok] Registered session hooks -> {path}")


def install(args):
    home, cp = args.target_home, args.copilot_home
    app = home / ".agent-os"
    copies = [(CORE / name, app / "core" / name) for name in CORE_FILES]
    copies.extend((CORE / name, app / name) for name in ROOT_DOCS)
    copies.extend((CORE / name, cp / name) for name in SKILL_FILES)
    for role in AGENTS:
        rel = Path("agents") / f"{role}.agent.md"
        copies.append((CORE / rel, cp / rel))
        if (home / ".claude").is_dir():
            copies.append((CORE / rel, home / ".claude" / rel))

    pack = Path("packs/vm-ops")
    if args.vm_ops or (sys.platform.startswith("linux") and (app / pack / "run_background.sh").is_file()):
        copies.extend((ROOT / pack / name, app / pack / name) for name in VM_FILES)

    extension = cp / "extensions/dual-plane-mission/extension.mjs"
    retired_optional = [
        (app / "core/bin/cockpit.py", RETIRED_OPTIONAL["bin/cockpit.py"]),
        (app / "core/hooks/continuation_gate.py", RETIRED_OPTIONAL["hooks/continuation_gate.py"]),
        (app / "core/hooks/hooks.example.json", RETIRED_OPTIONAL["hooks/hooks.example.json"]),
        (extension, RETIRED_OPTIONAL["extensions/dual-plane-mission/extension.mjs"]),
    ]
    optional = {"bin/spawn_worker.py": app / "core/bin/spawn_worker.py"}
    if not args.prune_optional:
        for rel, target in optional.items():
            if (args.with_optional or target.is_file()
                    or (args.vm_ops and rel == "bin/spawn_worker.py" and sys.platform.startswith("linux"))):
                copies.append((ROOT / "optional" / rel, target))

    missing = sorted({str(src) for src, _ in copies if not src.is_file()})
    if missing:
        raise SystemExit("Missing required install sources:\n  " + "\n  ".join(missing))
    if args.retire_only:
        retire_presets(app)
        return
    settings = cp / "settings.json"
    if settings.exists():
        raw = settings.read_text(encoding="utf-8-sig").strip()
        data = json.loads(raw or "{}")
        if not isinstance(data, dict) or not isinstance(data.get("subagents", {}), dict) or not isinstance(
                data.get("subagents", {}).get("agents", {}), dict):
            raise SystemExit(f"Invalid routing object in {settings}; installation stopped before copying files.")
    for src, target in copies:
        copy(src, target)
    register_hooks(app, cp, args)
    print(f"  [ok] Core -> {app / 'core'}; agents and skill -> {cp}")
    # Auto-retire only exact shipped v3 optional files unless --prune-optional is explicitly requested.
    for target, known_hashes in retired_optional:
        if not target.is_file() or target.is_symlink():
            continue
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        if args.prune_optional or digest in known_hashes:
            target.unlink()
            label = "pruned" if args.prune_optional else "retired v3"
            print(f"  [{label}] {target}")
        else:
            print(f"  [kept edited legacy] {target}")
    if extension.parent.is_dir() and not any(extension.parent.iterdir()):
        extension.parent.rmdir()
        print(f"  [retired v3] {extension.parent}")
    if args.prune_optional:
        for target in optional.values():
            if target.is_file():
                target.unlink()
                print(f"  [pruned] {target}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target-home", type=Path, required=True)
    parser.add_argument("--copilot-home", type=Path, required=True)
    parser.add_argument("--with-optional", action="store_true")
    parser.add_argument("--prune-optional", action="store_true")
    parser.add_argument("--no-hooks", action="store_true")
    parser.add_argument("--prune-hooks", action="store_true")
    parser.add_argument("--vm-ops", action="store_true")
    parser.add_argument("--retire-only", action="store_true", help="Clean shipped mirrors after settings merge.")
    install(parser.parse_args())
