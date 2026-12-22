#!/usr/bin/env python3
"""Unified Dual-Plane Agent OS v4.0 CLI (stdlib only)."""

from __future__ import annotations

from pathlib import Path
import sys

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

COMMANDS = {
    "witness": ("witness", "Evaluate an outcome contract against bound evidence and artifacts"),
    "probe": ("probe", "Run trusted boundary probes or compare ablation arms (probe run|ablate)"),
    "ablate": ("probe", "Shortcut for `probe ablate --baseline A --candidate B`"),
    "dream": ("dream", "Build evidence packets, validate tool-free dream cards, or show inbox"),
    "recall": ("knowledge", "Plain-text BM25 lexical recall across Markdown notes and dream runs"),
    "promote": ("knowledge", "Preview-first atomic knowledge promotion with recall round-trip proof"),
    "doctor": ("session_doctor", "Inspect settings, traces, hooks, and live-install parity"),
    "preset": ("set_models", "Inspect or apply model routing presets"),
    "decision": ("decision_view", "Evaluate a branching decision snapshot"),
}


def _usage() -> str:
    lines = ["Usage: agent-os <command> [args...]", "", "Commands:"]
    for name, (_, desc) in COMMANDS.items():
        lines.append(f"  {name:10s} {desc}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help"):
        print(_usage())
        return 0
    cmd, rest = args[0], args[1:]
    if cmd not in COMMANDS:
        print(f"Unknown command: {cmd}\n\n{_usage()}", file=sys.stderr)
        return 2
    mod_name, _ = COMMANDS[cmd]
    mod = __import__(mod_name)
    if cmd == "ablate":
        rest = ["ablate", *rest]
    elif cmd in ("recall", "promote"):
        rest = [cmd, *rest]
    return int(mod.main(rest) or 0)


if __name__ == "__main__":
    sys.exit(main())
