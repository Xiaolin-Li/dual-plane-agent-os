#!/usr/bin/env python3
"""Safe, idempotent marker-managed updater for ~/.copilot/copilot-instructions.md (stdlib only).

Rules:
1. If a single well-formed marker pair exists outside fenced code blocks, replace ONLY that range.
2. If duplicate or unmatched markers exist outside code fences, leave the file byte-for-byte
   untouched and print an actionable warning.
3. If no markers exist, check whether any exact known shipped legacy block matches verbatim
   outside fenced code blocks. If yes, back up once and migrate ONLY those exact lines to markers.
4. If the legacy heading appears with hand-edited content, leave the file byte-for-byte untouched
   and warn rather than deleting user edits or appending a duplicate block.
5. Otherwise append the marker-wrapped block cleanly, preserving CRLF/LF newline style.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import pathlib
import shutil
import sys
import tempfile
from datetime import datetime, timezone

START_MARKER = "<!-- >>> dual-plane-agent-os >>> -->"
END_MARKER = "<!-- <<< dual-plane-agent-os <<< -->"
LEGACY_HEADING = "# Dual-Plane Orchestration & Autonomous Continuation"

# SHA-256 of normalized (LF, rstripped) exact public shipped legacy snippet bodies:
# - v2.0.0..v2.1.1 (commit 3e93325)
# - v2.2.0 (commit 2bc8e95)
KNOWN_LEGACY_SHA256: set[str] = {
    "5c114662f3bf79af59111cc8dd1b122ddfb889f9cf3a440d1032db5f6d673887",
    "6fe64ebac53256baabd61baa230c8b31a90312af18df8e8da881fc8cb5e5b274",
}


def _normalize_block(text: str) -> str:
    return "\n".join(line.rstrip() for line in text.replace("\r\n", "\n").strip().splitlines())


def _hash_block(text: str) -> str:
    return hashlib.sha256(_normalize_block(text).encode("utf-8")).hexdigest()


def _fence_mask(lines: list[str]) -> list[bool]:
    """Return True for each line index that lies inside (or is a delimiter of) a fenced code block."""
    in_fence = False
    fence_char = ""
    fence_len = 0
    masked: list[bool] = []
    for line in lines:
        stripped = line.lstrip()
        if not in_fence:
            if stripped.startswith("```") or stripped.startswith("~~~"):
                ch = stripped[0]
                n = len(stripped) - len(stripped.lstrip(ch))
                if n >= 3:
                    in_fence = True
                    fence_char = ch
                    fence_len = n
                    masked.append(True)
                    continue
            masked.append(False)
        else:
            masked.append(True)
            if stripped.startswith(fence_char * fence_len) and stripped.strip() == fence_char * len(stripped.strip()):
                in_fence = False
                fence_char = ""
                fence_len = 0
    return masked


def _atomic_write_text(path: pathlib.Path, content: str, *, backup: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if backup and path.exists():
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        shutil.copy2(path, path.with_suffix(f".md.bak.{stamp}"))
    fd, tmp_name = tempfile.mkstemp(prefix=".instructions-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(content)
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def sync_instructions(
    target_path: pathlib.Path,
    snippet_path: pathlib.Path,
    *,
    extra_legacy_hashes: set[str] | None = None,
) -> tuple[str, str]:
    """Returns (action, message) where action in {'unchanged','created','updated','migrated','skipped'}."""
    snippet_text = snippet_path.read_text(encoding="utf-8").replace("\r\n", "\n").strip()
    managed_lines = [START_MARKER, *snippet_text.splitlines(), END_MARKER]

    if not target_path.exists():
        newline = "\r\n" if os.name == "nt" else "\n"
        content = newline.join(managed_lines) + newline
        _atomic_write_text(target_path, content, backup=False)
        return "created", f"Created managed instructions -> {target_path}"

    raw = target_path.read_text(encoding="utf-8")
    newline = "\r\n" if "\r\n" in raw else "\n"
    trailing_nl = raw.endswith("\n")
    lines = raw.replace("\r\n", "\n").splitlines()
    masked = _fence_mask(lines)

    starts = [i for i, ln in enumerate(lines) if not masked[i] and ln.strip() == START_MARKER]
    ends = [i for i, ln in enumerate(lines) if not masked[i] and ln.strip() == END_MARKER]

    # Case 1: Markers present
    if starts or ends:
        if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
            return (
                "skipped",
                f"Ambiguous or unmatched Dual-Plane markers in {target_path}; left untouched for manual review.",
            )
        new_lines = lines[: starts[0]] + managed_lines + lines[ends[0] + 1 :]
        new_raw = newline.join(new_lines) + (newline if trailing_nl or not new_lines else "")
        if new_raw == raw:
            return "unchanged", f"Managed instructions already up to date: {target_path}"
        _atomic_write_text(target_path, new_raw, backup=True)
        return "updated", f"Updated managed instructions block -> {target_path}"

    # Case 2: No markers — check for legacy heading outside code fences
    legacy_idxs = [i for i, ln in enumerate(lines) if not masked[i] and ln.strip() == LEGACY_HEADING]
    if legacy_idxs:
        allowed_hashes = set(KNOWN_LEGACY_SHA256)
        if extra_legacy_hashes:
            allowed_hashes |= extra_legacy_hashes

        matched_span: tuple[int, int] | None = None
        for idx in legacy_idxs:
            # Scan candidate end lines (exact block length matches known legacy hashes without eating trailing user sections)
            for end in range(idx + 1, len(lines) + 1):
                candidate = "\n".join(lines[idx:end])
                if _hash_block(candidate) in allowed_hashes:
                    if matched_span is not None:
                        return (
                            "skipped",
                            f"Multiple legacy Dual-Plane blocks found in {target_path}; left untouched.",
                        )
                    matched_span = (idx, end)
                    break

        if matched_span is None:
            return (
                "skipped",
                f"Custom/edited '{LEGACY_HEADING}' section found in {target_path}; left byte-for-byte untouched. "
                f"Review latest snippet at {snippet_path}.",
            )

        s_idx, e_idx = matched_span
        new_lines = lines[:s_idx] + managed_lines + lines[e_idx:]
        new_raw = newline.join(new_lines) + (newline if trailing_nl else newline)
        _atomic_write_text(target_path, new_raw, backup=True)
        return "migrated", f"Migrated exact legacy instructions block to managed markers -> {target_path}"

    # Case 3: Clean append
    prefix = lines[:]
    while prefix and prefix[-1].strip() == "":
        prefix.pop()
    new_lines = (prefix + [""] + managed_lines) if prefix else managed_lines
    new_raw = newline.join(new_lines) + newline
    _atomic_write_text(target_path, new_raw, backup=True)
    return "updated", f"Added Dual-Plane orchestration block -> {target_path}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Safely update managed Dual-Plane block in copilot-instructions.md.")
    parser.add_argument("--target", required=True, type=pathlib.Path)
    parser.add_argument("--snippet", required=True, type=pathlib.Path)
    parser.add_argument("--legacy-file", action="append", type=pathlib.Path, default=[], help="Optional extra exact legacy body file(s) to recognize during migration.")
    parser.add_argument("--strict", action="store_true", help="Exit 1 when skipped due to ambiguity/manual edits.")
    args = parser.parse_args(argv)

    extra_hashes: set[str] = set()
    for lf in args.legacy_file:
        if lf.exists():
            extra_hashes.add(_hash_block(lf.read_text(encoding="utf-8")))

    action, msg = sync_instructions(args.target, args.snippet, extra_legacy_hashes=extra_hashes)
    prefix = "[warn]" if action == "skipped" else "[ok]  "
    print(f"  {prefix} {msg}")
    if action == "skipped" and args.strict:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
