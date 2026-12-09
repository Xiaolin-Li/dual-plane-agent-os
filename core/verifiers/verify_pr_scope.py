#!/usr/bin/env python3
"""Plane-0 deterministic git diff & PR scope verifier (stdlib only).

Guards against bundled multi-concern PRs, leaked secrets/personal paths, and
missing test verification receipts. Exit 0 on pass, exit 1 on hard failure.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import subprocess
import sys

SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("GitHub token", re.compile(r"\b(?:ghp|gho|ghu|ghs|github_pat)_[A-Za-z0-9_]{20,}\b")),
    ("AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Private key block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("Bearer token literal", re.compile(r"Authorization:\s*Bearer\s+[A-Za-z0-9\-._~+/]{24,}", re.I)),
    ("Personal Windows path", re.compile(r"C:\\Users\\[A-Za-z0-9._-]+\\", re.I)),
]


def _run_git(repo: pathlib.Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _added_lines(diff_text: str):
    file = new_line = None
    for line in diff_text.split("\n"):
        if line.startswith("diff --git "):
            file = new_line = None
        elif new_line is None and line.startswith("+++ "):
            file = line[4:].rstrip("\t")  # Keep Git's quoted path as an opaque identity.
        elif file is not None and (hunk := re.match(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@", line)):
            new_line = int(hunk[1])
        elif new_line is not None and line.startswith(("+", " ")):
            if line.startswith("+"):
                yield file, new_line, line[1:]
            new_line += 1


def verify_pr_scope(
    repo: pathlib.Path,
    *,
    base: str | None = None,
    max_files: int = 25,
    max_top_dirs: int = 4,
    allow_personal_paths: bool = False,
    receipt_path: pathlib.Path | None = None,
) -> dict[str, object]:
    errors: list[str] = []
    warnings: list[str] = []

    check_git = _run_git(repo, ["rev-parse", "--is-inside-work-tree"])
    if check_git.returncode != 0:
        return {
            "repo": str(repo),
            "passed": False,
            "errors": [f"Not a git repository: {repo}"],
            "warnings": [],
        }

    if base:
        names_proc = _run_git(repo, ["diff", "--name-only", f"{base}...HEAD"])
        diff_proc = _run_git(repo, ["diff", "--unified=0", f"{base}...HEAD"])
    else:
        names_proc = _run_git(repo, ["diff", "--name-only", "HEAD"])
        staged_proc = _run_git(repo, ["diff", "--cached", "--name-only"])
        if names_proc.returncode != 0:
            # Repository with no commits yet: inspect untracked + staged
            names_proc = _run_git(repo, ["status", "--porcelain"])
            files = [
                line[3:].strip()
                for line in names_proc.stdout.splitlines()
                if len(line) > 3
            ]
            diff_text = _run_git(repo, ["diff", "--cached", "--unified=0"]).stdout
        else:
            files = sorted(
                set(
                    f.strip()
                    for f in (names_proc.stdout + "\n" + staged_proc.stdout).splitlines()
                    if f.strip()
                )
            )
            diff_text = (
                _run_git(repo, ["diff", "--unified=0", "HEAD"]).stdout
                + "\n"
                + _run_git(repo, ["diff", "--cached", "--unified=0"]).stdout
            )
        diff_proc = None

    if base:
        if names_proc.returncode != 0:
            errors.append(f"git diff against base '{base}' failed: {names_proc.stderr.strip()}")
            files = []
            diff_text = ""
        else:
            files = [f.strip() for f in names_proc.stdout.splitlines() if f.strip()]
            diff_text = diff_proc.stdout if diff_proc else ""

    top_dirs = sorted({f.split("/")[0] for f in files if "/" in f})
    if len(files) > max_files:
        warnings.append(
            f"Large diff: {len(files)} files changed (threshold={max_files}). Confirm single work-item scope."
        )
    if len(top_dirs) > max_top_dirs:
        warnings.append(
            f"Wide subsystem spread ({len(top_dirs)} top-level dirs: {', '.join(top_dirs)}). Check for bundled tasks."
        )

    reported = set()
    for file, new_line, line in _added_lines(diff_text):
        for label, pat in SECRET_PATTERNS:
            if allow_personal_paths and label == "Personal Windows path":
                continue
            for match in pat.finditer(line):
                key = (file, new_line, label, match.group())
                if key not in reported:
                    reported.add(key)
                    errors.append(f"Potential leak ({label}) detected in added diff line.")

    if receipt_path is not None:
        if not receipt_path.exists():
            errors.append(f"Required receipt not found: {receipt_path}")
        else:
            try:
                rec = json.loads(receipt_path.read_text(encoding="utf-8"))
                checks = rec.get("checks_executed", [])
                passing = [c for c in checks if c.get("exit_code") == 0]
                if not passing:
                    errors.append("Receipt has no passing (exit_code=0) verification command.")
            except Exception as exc:
                errors.append(f"Invalid receipt JSON: {exc}")

    return {
        "repo": str(repo),
        "base": base or "working-tree",
        "files_changed": len(files),
        "top_dirs": top_dirs,
        "passed": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify git diff scope and leak hygiene.")
    parser.add_argument("--repo", type=pathlib.Path, default=pathlib.Path("."))
    parser.add_argument("--base", type=str, default=None, help="Base git ref (e.g. origin/main)")
    parser.add_argument("--max-files", type=int, default=25)
    parser.add_argument("--max-top-dirs", type=int, default=4)
    parser.add_argument("--allow-personal-paths", action="store_true")
    parser.add_argument("--receipt", type=pathlib.Path, default=None)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    result = verify_pr_scope(
        args.repo,
        base=args.base,
        max_files=args.max_files,
        max_top_dirs=args.max_top_dirs,
        allow_personal_paths=args.allow_personal_paths,
        receipt_path=args.receipt,
    )

    if args.json:
        print(json.dumps(result, indent=2))
    else:
        tag = "PASS" if result["passed"] else "FAIL"
        print(
            f"[{tag}] {result['repo']} ({result['base']}): {result['files_changed']} files, top_dirs={result['top_dirs']}"
        )
        for err in result["errors"]:
            print(f"  ERROR: {err}")
        for warn in result["warnings"]:
            print(f"  WARN:  {warn}")

    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
