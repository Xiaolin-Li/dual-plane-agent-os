#!/usr/bin/env python3
"""Shared file manifest and upgrade rules for both native installers."""

import argparse
import hashlib
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "core"
AGENTS = ("clean-verifier", "deep-builder", "editorial-designer", "source-scout")
SKILL_FILES = ("skills/human-grade-engineering/SKILL.md", "skills/human-grade-engineering/editorial-review.md")
ROOT_DOCS = ("AGENTS.md", "copilot-instructions-snippet.md")
CORE_FILES = (
    "verifiers/check_artifact.py", "verifiers/verify_html.py", "verifiers/verify_pr_scope.py",
    "verifiers/watch_delta.py", "contracts/artifact-schemas.json", "bin/set_models.py",
    "bin/sync_instructions.py", "launchers/launchers.sh", "launchers/launchers.ps1",
    "models.default.json", "models.gemini-forward.json", *ROOT_DOCS,
)
VM_FILES = ("README.md", "vm_preflight.sh", "run_background.sh")
# Exact SHA-256 digests of the release blobs and their CRLF checkouts.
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
    optional = {name: app / "core" / name for name in (
        "bin/cockpit.py", "bin/spawn_worker.py",
        "hooks/continuation_gate.py", "hooks/hooks.example.json")}
    optional["workflows/dual-plane-mission/extension.mjs"] = extension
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
    for src, target in copies:
        copy(src, target)
    print(f"  [ok] Core -> {app / 'core'}; agents and skill -> {cp}")
    if args.prune_optional:
        for target in optional.values():
            if target.is_file():
                target.unlink()
                print(f"  [pruned] {target}")
    if args.prune_optional and extension.parent.is_dir() and not any(extension.parent.iterdir()):
        extension.parent.rmdir()
        print(f"  [pruned] {extension.parent}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target-home", type=Path, required=True)
    parser.add_argument("--copilot-home", type=Path, required=True)
    parser.add_argument("--with-optional", action="store_true")
    parser.add_argument("--prune-optional", action="store_true")
    parser.add_argument("--vm-ops", action="store_true")
    parser.add_argument("--retire-only", action="store_true", help="Clean shipped mirrors after settings merge.")
    install(parser.parse_args())
