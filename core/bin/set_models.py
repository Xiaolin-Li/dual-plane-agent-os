#!/usr/bin/env python3
"""Single-source-of-truth model preset manager for Dual-Plane Agent OS (stdlib only).

Reads and updates ~/.copilot/settings.json (or $COPILOT_HOME/settings.json) directly —
never stores a second drifting runtime state file. Presets in core/models.*.json are
recipes applied cleanly onto settings.json with atomic writes and backup-only-on-change.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import pathlib
import shutil
import sys
import tempfile
from datetime import datetime, timezone

ROUTING_FIELDS = ("model", "effortLevel", "contextTier")
RETIRED_PINS = ("general-purpose", "explore", "task")

# Frozen routing from the shipped recipes, independent of today's mutable preset files.
_ASTRA = ("gpt-6.2-astra", "xhigh")
_GEMINI = ("gemini-4-neon", "high")
_LEGACY_GEMINI = {
    "deep-builder": _GEMINI, "general-purpose": _GEMINI, "task": _GEMINI,
    "source-scout": _GEMINI, "explore": ("gemini-4-neon", "medium"),
    "editorial-designer": ("gemini-4-neon", "xhigh"), "clean-verifier": _ASTRA,
    "code-review": _ASTRA, "rubber-duck": _ASTRA,
}
LEGACY_SHIPPED_PRESETS = {
    "v2.2 gemini-forward": _LEGACY_GEMINI,
    "v2.2 split-eng": {
        **_LEGACY_GEMINI, "deep-builder": _ASTRA, "general-purpose": _ASTRA,
        "task": ("gpt-6.2-astra", "high"), "source-scout": ("gpt-6.2-sol", "high"),
        "explore": ("gpt-6.2-sol", "medium"),
    },
}


def launch_defaults(settings: dict, launcher: str) -> dict[str, str]:
    path = pathlib.Path(__file__).resolve().parents[1] / "models.default.json"
    recipe = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(settings, dict):
        raise ValueError("Expected a settings object")
    if launcher == "eng":
        current = settings
        for key in ("subagents", "agents", "deep-builder"):
            current = current.get(key, {})
            if not isinstance(current, dict):
                raise ValueError(f"Expected an object at {key} in builder routing")
        builder = recipe["subagents"]["agents"]["deep-builder"]
        return {
            "model": os.environ.get("AGENT_OS_BUILDER_MODEL") or current.get("model") or builder["model"],
            "effortLevel": current.get("effortLevel") or builder["effortLevel"],
            "contextTier": current.get("contextTier") or settings.get("contextTier") or builder["contextTier"],
        }
    if launcher != "chief":
        raise ValueError(f"Unknown launcher: {launcher}")
    return {
        "model": os.environ.get("AGENT_OS_PRINCIPAL_MODEL") or settings.get("model") or recipe["principalModel"],
        "effortLevel": settings.get("effortLevel") or recipe["effortLevel"],
        "contextTier": settings.get("contextTier") or recipe["contextTier"],
    }


def chief_defaults(settings: dict) -> dict[str, str]:
    return launch_defaults(settings, "chief")


def previous_pins(agents: dict) -> bool:
    """Only an exact, complete v2 table is eligible for removing shipped pins."""
    for older in LEGACY_SHIPPED_PRESETS.values():
        routing = {**older, "general-purpose": _GEMINI, "editorial-designer": _GEMINI}
        shipped = {role: dict(model=model, effortLevel=effort, contextTier="long_context")
                   for role, (model, effort) in routing.items()}
        shipped["rubber-duck"]["autoInvoke"] = True
        if agents == shipped:
            return True
    return False


def resolve_copilot_home(target_home: pathlib.Path | None = None,
                         copilot_home: pathlib.Path | None = None) -> pathlib.Path:
    if copilot_home is not None:
        return copilot_home.expanduser()
    if target_home is not None:
        return target_home / ".copilot"
    env_home = os.environ.get("COPILOT_HOME", "").strip()
    if env_home:
        return pathlib.Path(env_home).expanduser()
    return pathlib.Path.home() / ".copilot"


def discover_presets(extra_dirs: list[pathlib.Path] | None = None) -> dict[str, pathlib.Path]:
    """Discover preset recipes from core/ and ~/.agent-os/."""
    script_core = pathlib.Path(__file__).resolve().parent.parent
    search_dirs: list[pathlib.Path] = []
    if extra_dirs:
        search_dirs.extend(extra_dirs)
    search_dirs.extend([
        script_core,
        pathlib.Path.home() / ".agent-os" / "core",
    ])

    found: dict[str, pathlib.Path] = {}
    for d in search_dirs:
        if not d.exists() or not d.is_dir():
            continue
        for p in sorted(d.glob("models.*.json")):
            stem = p.name[len("models.") : -len(".json")]
            if stem == "split-eng":
                continue
            fallback = "balanced" if stem == "default" else stem
            try:
                data = json.loads(p.read_text(encoding="utf-8-sig"))
                name = str(data.get("preset") or fallback)
            except (OSError, ValueError, AttributeError):
                continue
            if name == "split-eng" or (stem == "default" and name == "gemini-forward"):
                continue
            found.setdefault(name, p)
            if stem == "default":
                found.setdefault("default", p)
    return found


def load_preset(name_or_path: str, presets: dict[str, pathlib.Path]) -> tuple[str, dict]:
    cand = pathlib.Path(name_or_path).expanduser()
    retired_path = pathlib.PureWindowsPath(name_or_path).name == "models.split-eng.json"
    if name_or_path == "split-eng" or (retired_path and not cand.exists()):
        print("Note: 'split-eng' is now the 'balanced' specialist preset.", file=sys.stderr)
        name_or_path = "balanced"
        cand = presets[name_or_path]
    elif not cand.is_file():
        if name_or_path not in presets:
            available = sorted(k for k in presets if k != "default")
            raise ValueError(f"Unknown preset '{name_or_path}'. Available: {', '.join(available) or '(none)'}")
        cand = presets[name_or_path]
    data = json.loads(cand.read_text(encoding="utf-8-sig"))
    _validate_preset(data, str(cand))
    fallback = "balanced" if cand.name == "models.default.json" else cand.stem.removeprefix("models.")
    return str(data.get("preset") or fallback), data


def _validate_preset(data: object, source: str) -> None:
    if not isinstance(data, dict):
        raise ValueError(f"Preset {source} must be a JSON object")
    sub = data.get("subagents")
    if not isinstance(sub, dict) or not isinstance(sub.get("agents"), dict) or not sub["agents"]:
        raise ValueError(f"Preset {source} must contain non-empty subagents.agents")
    for role, cfg in sub["agents"].items():
        if not isinstance(cfg, dict) or not cfg.get("model"):
            raise ValueError(f"Preset {source}: subagents.agents.{role} must define 'model'")


def _atomic_write_json(path: pathlib.Path, content: str, prev_stat: tuple[int, int] | None) -> bool:
    """Write JSON atomically only if content changed; abort on concurrent modification."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        cur_raw = path.read_text(encoding="utf-8-sig")
        if cur_raw == content:
            return False
        st = path.stat()
        if prev_stat is not None and (st.st_mtime_ns, st.st_size) != prev_stat:
            raise RuntimeError(f"Aborted: {path} was modified concurrently during update.")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        shutil.copy2(path, path.with_suffix(f".json.bak.{stamp}"))

    fd, tmp_name = tempfile.mkstemp(prefix=".settings-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise
    return True


def _fill_harness_controls(data: dict, preset: dict) -> None:
    for field in ("toolSearch", "contextManagementTools"):
        data.setdefault(field, preset.get(field, True))
    footer = data.setdefault("footer", {})
    if isinstance(footer, dict):
        for field in ("showModelEffort", "showContextWindow", "showYolo", "showSchedules"):
            footer.setdefault(field, preset.get("footer", {}).get(field, True))
    data.setdefault("subagents", {}).setdefault("maxDepth", preset["subagents"].get("maxDepth", 1))


def apply_preset(
    settings_path: pathlib.Path,
    preset: dict,
    *,
    sync_existing: bool = False,
    adopt_legacy: bool = False,
) -> tuple[bool, list[str]]:
    """Merge preset into settings.json.

    sync_existing=False (--fill-missing, used by ordinary install):
      Fills ONLY missing keys/fields. Preserves explicit user models (including explicit
      'inherit'), effort levels, context tiers, autoInvoke, and unknown fields.
    adopt_legacy=True (--adopt-legacy):
      Atomically upgrades untouched shipped legacy presets to the target preset;
      otherwise behaves strictly like --fill-missing and preserves all user edits.
    sync_existing=True (used by `agent-os-preset <name>` and `install --sync-models`):
      Updates top-level effort/context and routing fields (model, effortLevel, contextTier) per preset role,
      plus autoInvoke only if absent; preserves all unrelated settings and unknown keys.
    """
    prev_stat: tuple[int, int] | None = None
    data: dict = {}
    if settings_path.exists():
        st = settings_path.stat()
        prev_stat = (st.st_mtime_ns, st.st_size)
        raw = settings_path.read_text(encoding="utf-8-sig").strip()
        if raw:
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise ValueError(f"{settings_path} does not contain a JSON object")
            data = parsed

    before = copy.deepcopy(data)
    changes: list[str] = []

    # Do not rewrite an untouched migration candidate for unrelated UI defaults.
    was_legacy = _legacy_preset(before)
    effective_sync = not before or sync_existing or (adopt_legacy and was_legacy is not None)
    preset_sub = preset["subagents"]
    sub = data.setdefault("subagents", {})
    if not isinstance(sub, dict):
        raise ValueError(f"{settings_path}: 'subagents' must be a JSON object")
    if effective_sync or not was_legacy:
        data.setdefault("experimental", True)
        data.setdefault("showReasoning", True)
        _fill_harness_controls(data, preset)
    for field, fallback in (("effortLevel", "xhigh"), ("contextTier", "long_context")):
        if effective_sync and field in preset and data.get(field) != preset[field]:
            changes.append(f"{field}: {data.get(field, '<unset>')} -> {preset[field]}")
            data[field] = preset[field]
        else:
            data.setdefault(field, preset.get(field, fallback))
    sub.setdefault("maxConcurrency", preset_sub.get("maxConcurrency", 4))
    sub.setdefault("contextManagementTools", preset_sub.get("contextManagementTools", True))
    agents = sub.setdefault("agents", {})
    if not isinstance(agents, dict):
        raise ValueError(f"{settings_path}: 'subagents.agents' must be a JSON object")

    if (adopt_legacy or sync_existing) and (was_legacy or previous_pins(agents)):
        for role in RETIRED_PINS:
            if role not in preset_sub["agents"]:
                del agents[role]
                changes.append(f"{role}: removed shipped pin; use host routing")

    for role, target in preset_sub["agents"].items():
        cur = agents.get(role)
        if not isinstance(cur, dict):
            agents[role] = dict(target)
            changes.append(f"{role}: (unset) -> {target.get('model')} ({target.get('effortLevel', 'default')})")
            continue

        old_sig = f"{cur.get('model')} ({cur.get('effortLevel', 'default')}, {cur.get('contextTier', 'default')})"
        role_changed = False
        if effective_sync:
            for field in ROUTING_FIELDS:
                if field in target and cur.get(field) != target[field]:
                    cur[field] = target[field]
                    role_changed = True
            for k, v in target.items():
                if k not in ROUTING_FIELDS and k not in cur:
                    cur[k] = v
                    role_changed = True
        else:
            for k, v in target.items():
                if k not in cur or cur[k] is None or cur[k] == "":
                    cur[k] = v
                    role_changed = True

        if role_changed:
            new_sig = f"{cur.get('model')} ({cur.get('effortLevel', 'default')}, {cur.get('contextTier', 'default')})"
            changes.append(f"{role}: {old_sig} -> {new_sig}")

    # Keep sparse custom routing distinguishable on future installs too. Never
    # manufacture an "untouched shipped preset" by filling its missing fields.
    old_agents = before.get("subagents", {}).get("agents", {})
    manufactured = _legacy_preset(data) or (agents != old_agents and (
        _legacy_preset(data, ignore_missing_retired=True) or previous_pins(agents)
    ))
    if not effective_sync and before and not was_legacy and manufactured and not _legacy_preset(preset):
        print("Preserved custom routing: filling missing fields would make it look like a legacy preset.",
              file=sys.stderr)
        data = copy.deepcopy(before)
        _fill_harness_controls(data, preset)
        if _legacy_preset(data):  # Complete legacy routing missing only its identity-bearing footer flag.
            data["footer"].pop("showModelEffort")
        changes.clear()
    if data == before and settings_path.exists():
        return False, []

    rendered = json.dumps(data, indent=2) + "\n"
    wrote = _atomic_write_json(settings_path, rendered, prev_stat)
    return wrote, changes


def _legacy_preset(data: dict, *, ignore_missing_retired: bool = False) -> str | None:
    """Only mark untouched managed settings as safe for automatic adoption."""
    sub, footer = data.get("subagents"), data.get("footer")
    if not isinstance(sub, dict) or not isinstance(footer, dict):
        return None
    if not (data.get("effortLevel") == "xhigh" and data.get("contextTier") == "long_context"
            and footer.get("showModelEffort") is True
            and data.get("principalModel", "gemini-4-neon") == "gemini-4-neon"
            and sub.get("maxConcurrency") == 4 and sub.get("contextManagementTools") is True):
        return None
    for label, routing in LEGACY_SHIPPED_PRESETS.items():
        expected = {role: dict(model=model, effortLevel=effort, contextTier="long_context")
                    for role, (model, effort) in routing.items()}
        expected["rubber-duck"]["autoInvoke"] = True
        if ignore_missing_retired:
            for role in RETIRED_PINS:
                if role not in sub["agents"]:
                    expected.pop(role)
                elif isinstance(sub["agents"][role], dict):
                    expected[role] = {k: v for k, v in expected[role].items() if k in sub["agents"][role]}
        if sub.get("agents") == expected:
            return f"legacy ({label})"
    return None


def detect_status(settings_path: pathlib.Path, presets: dict[str, pathlib.Path]) -> dict[str, object]:
    data: dict = {}
    if settings_path.exists():
        raw = settings_path.read_text(encoding="utf-8-sig").strip()
        if raw:
            data = json.loads(raw)

    agents = (data.get("subagents") or {}).get("agents") or {}
    exact_match: str | None = None
    best_base: str | None = None
    best_diffs: list[str] = []

    named_presets = sorted({k: v for k, v in presets.items() if k != "default"}.items())
    for pname, ppath in named_presets:
        try:
            pdata = json.loads(ppath.read_text(encoding="utf-8-sig"))
            p_agents = pdata["subagents"]["agents"]
        except Exception:
            continue
        diffs = [f"{field}={data.get(field, '<unset>')} (preset: {pdata[field]})"
                 for field in ("effortLevel", "contextTier")
                 if field in pdata and data.get(field) != pdata[field]]
        for role, pcfg in p_agents.items():
            acfg = agents.get(role) or {}
            for field in ROUTING_FIELDS:
                if field in pcfg and acfg.get(field) != pcfg[field]:
                    diffs.append(f"{role}.{field}={acfg.get(field, '<unset>')} (preset: {pcfg[field]})")
        for role in sorted(agents.keys() - p_agents.keys()):
            for field in ROUTING_FIELDS:
                if field in agents[role]:
                    diffs.append(f"{role}.{field}={agents[role][field]} (host override)")
        if not diffs:
            exact_match = pname
            best_base = pname
            best_diffs = []
            break
        if best_base is None or len(diffs) < len(best_diffs):
            best_base = pname
            best_diffs = diffs

    env_overrides = {
        k: os.environ[k]
        for k in ("AGENT_OS_PRINCIPAL_MODEL", "AGENT_OS_BUILDER_MODEL", "AGENT_OS_CLI")
        if os.environ.get(k)
    }

    roles_summary = {}
    for role in sorted(agents):
        cfg = agents.get(role) or {}
        roles_summary[role] = {
            "model": cfg.get("model", "<unset>"),
            "effortLevel": cfg.get("effortLevel", "<default>"),
            "contextTier": cfg.get("contextTier", "<default>"),
        }

    legacy = _legacy_preset(data) if exact_match is None else None
    chief = chief_defaults(data)
    return {
        "settings_path": str(settings_path),
        "active_preset": exact_match or legacy or "custom",
        "harness_controls": {
            "toolSearch": data.get("toolSearch"),
            "contextManagementTools": data.get("contextManagementTools"),
            "maxDepth": (data.get("subagents") or {}).get("maxDepth"),
            "footer": data.get("footer", {}),
        },
        "is_legacy_default": legacy is not None,
        "closest_preset": best_base,
        "diffs_from_closest": best_diffs,
        "principal_launch_default": chief["model"],
        "principal_effort": chief["effortLevel"],
        "principal_context": chief["contextTier"],
        "roles": roles_summary,
        "env_overrides": env_overrides,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Inspect or switch Dual-Plane Agent OS model presets.")
    parser.add_argument("--target-home", type=pathlib.Path, default=None, help="Override home directory.")
    parser.add_argument("--copilot-home", type=pathlib.Path, help="Use this settings directory directly.")
    parser.add_argument("--preset-dir", type=pathlib.Path, default=None, help="Additional preset directory.")
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")

    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("status", help="Show active subagent routing from settings.json.")
    sub.add_parser("list", help="List available presets.")
    sub.add_parser("chief", help="Resolve the next chief launch, not a running session.")
    sub.add_parser("eng", help="Resolve the next eng launch from the builder role.")

    p_apply = sub.add_parser("apply", help="Apply a preset to settings.json.")
    p_apply.add_argument("preset", help="Preset name (balanced, gemini-forward) or JSON path.")
    mode_grp = p_apply.add_mutually_exclusive_group()
    mode_grp.add_argument("--fill-missing", action="store_true", help="Only fill missing fields; preserve explicit choices.")
    mode_grp.add_argument("--adopt-legacy", action="store_true", help="Atomically adopt preset only when existing settings match an untouched legacy default; otherwise fill missing only.")

    args = parser.parse_args(argv)
    cmd = args.cmd or "status"

    extra_dirs = [args.preset_dir] if args.preset_dir else None
    presets = discover_presets(extra_dirs)
    settings_path = resolve_copilot_home(args.target_home, args.copilot_home) / "settings.json"

    try:
        if cmd in ("chief", "eng"):
            settings = json.loads(settings_path.read_text(encoding="utf-8-sig")) if settings_path.exists() else {}
            values = launch_defaults(settings, cmd)
            if any(not isinstance(v, str) or not v.strip() or any(c.isspace() for c in v)
                   or v.startswith("-") for v in values.values()):
                raise ValueError(f"Invalid {cmd} routing in settings, environment or recipe")
            print(json.dumps(values) if args.json else "\t".join(values[k] for k in ROUTING_FIELDS))
            return 0
        if cmd == "list":
            rows = []
            for name in sorted({k for k in presets if k != "default"}):
                pdata = json.loads(presets[name].read_text(encoding="utf-8-sig"))
                pa = pdata["subagents"]["agents"]
                rows.append({
                    "preset": name,
                    "default": name == "balanced",
                    "path": str(presets[name]),
                    "builder": f"{pa.get('deep-builder', {}).get('model')} ({pa.get('deep-builder', {}).get('effortLevel')})",
                    "verifier": f"{pa.get('clean-verifier', {}).get('model')} ({pa.get('clean-verifier', {}).get('effortLevel')})",
                    "scout": f"{pa.get('source-scout', {}).get('model')} ({pa.get('source-scout', {}).get('effortLevel')})",
                    "editorial-designer": f"{pa.get('editorial-designer', {}).get('model')} ({pa.get('editorial-designer', {}).get('effortLevel')})",
                })
            if args.json:
                print(json.dumps(rows, indent=2))
            else:
                print("Available Dual-Plane Agent OS presets:")
                for r in rows:
                    label = r["preset"] + (" (default)" if r["default"] else "")
                    print(f"  - {label} | #2 Builder: {r['builder']} | #3 Verifier: {r['verifier']} | Scout: {r['scout']}"
                          f" | editorial-designer: {r['editorial-designer']}")
            return 0

        if cmd == "status":
            st = detect_status(settings_path, presets)
            if args.json:
                print(json.dumps(st, indent=2))
            else:
                label = st["active_preset"]
                if label == "custom" and st["closest_preset"]:
                    label = f"custom (closest: {st['closest_preset']})"
                print(f"Active preset : {label}")
                print(f"Settings file : {st['settings_path']}")
                routing = ["no launcher override" if st[k] == "inherit" else st[k]
                           for k in ("principal_effort", "principal_context")]
                print(f"  #1 chief    : {st['principal_launch_default']} ({', '.join(routing)})")
                for role, cfg in st["roles"].items():
                    print(f"  {role:18s}: {cfg['model']} ({cfg['effortLevel']}, {cfg['contextTier']})")
                if st["active_preset"] == "custom" and st["diffs_from_closest"]:
                    print("Overrides     : " + "; ".join(st["diffs_from_closest"][:6]))
                if st["env_overrides"]:
                    print("Env overrides : " + ", ".join(f"{k}={v}" for k, v in st["env_overrides"].items()))
                print("Scope note    : Applies to NEW sessions (already-open terminals keep their loaded subagent models).")
            return 0

        if cmd == "apply":
            pname, pdata = load_preset(args.preset, presets)
            mode = "adopt-legacy" if args.adopt_legacy else ("fill-missing" if args.fill_missing else "sync")
            wrote, changes = apply_preset(
                settings_path,
                pdata,
                sync_existing=(mode == "sync"),
                adopt_legacy=args.adopt_legacy,
            )
            result = {
                "preset": pname,
                "mode": mode,
                "settings_path": str(settings_path),
                "changed": wrote,
                "changes": changes,
            }
            if args.json:
                print(json.dumps(result, indent=2))
            elif wrote:
                print(f"  [ok] Updated {settings_path} ({pname}, {result['mode']}):")
                for c in changes:
                    print(f"       - {c}")
                if mode != "fill-missing":
                    print("  Note: Applies to NEW sessions (run `chief` or `eng` in a new terminal; open sessions keep prior routing).")
            else:
                print(f"  [ok] No changes written ({pname}): {settings_path}")
            return 0
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
