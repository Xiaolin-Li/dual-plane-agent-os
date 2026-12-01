#!/usr/bin/env python3
"""Plane-0 deterministic HTML deliverable verifier (stdlib only).

Checks internal anchors, interactive tab targets, local file links/images,
empty/placeholder links, light-theme compliance, and defensive contrast repetition.
Exit 0 on pass, exit 1 on any hard error.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
from html.parser import HTMLParser
from urllib.parse import unquote, urlparse

DARK_BG_RE = re.compile(
    r"(?:--bg|background(?:-color)?)\s*:\s*#([0-9a-fA-F]{3,6})\b"
)
CONTRAST_RE = re.compile(
    r"(?:does not mean|does not prove|is not proof|不代表|并不是)", re.IGNORECASE
)


def _hex_luminance(hex_code: str) -> float:
    if len(hex_code) == 3:
        hex_code = "".join(c * 2 for c in hex_code)
    r = int(hex_code[0:2], 16) / 255.0
    g = int(hex_code[2:4], 16) / 255.0
    b = int(hex_code[4:6], 16) / 255.0
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


class _HTMLInspector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ids: set[str] = set()
        self.anchors: list[str] = []
        self.links: list[str] = []
        self.assets: list[str] = []
        self.tab_targets: list[str] = []
        self.title: str = ""
        self._in_title = False
        self._in_skip = 0
        self.visible_text: list[str] = []
        self.styles: list[str] = []
        self._in_style = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        d = {k: (v or "") for k, v in attrs}
        if d.get("id"):
            self.ids.add(d["id"])
        if d.get("data-tab"):
            self.tab_targets.append(d["data-tab"])
        if tag == "a" and "href" in d:
            href = d["href"].strip()
            if href.startswith("#"):
                self.anchors.append(href)
            else:
                self.links.append(href)
        if tag in ("img", "script", "source") and d.get("src"):
            self.assets.append(d["src"].strip())
        if tag == "link" and d.get("href"):
            self.assets.append(d["href"].strip())
        if tag == "title":
            self._in_title = True
        if tag == "style":
            self._in_style = True
            self._in_skip += 1
        elif tag in ("script", "pre", "code"):
            self._in_skip += 1

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        if tag == "style":
            self._in_style = False
            self._in_skip = max(0, self._in_skip - 1)
        elif tag in ("script", "pre", "code"):
            self._in_skip = max(0, self._in_skip - 1)

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        if self._in_style:
            self.styles.append(data)
        elif self._in_skip == 0:
            self.visible_text.append(data)


def verify_html(
    file_path: pathlib.Path, *, allow_dark: bool = False
) -> dict[str, object]:
    errors: list[str] = []
    warnings: list[str] = []

    if not file_path.exists():
        return {
            "file": str(file_path),
            "passed": False,
            "errors": [f"File not found: {file_path}"],
            "warnings": [],
        }

    raw = file_path.read_text(encoding="utf-8", errors="replace")
    inspector = _HTMLInspector()
    inspector.feed(raw)

    if not inspector.title.strip():
        errors.append("Missing <title> content.")

    for href in inspector.anchors:
        if href == "#":
            errors.append("Dead placeholder anchor href='#' found.")
        elif href[1:] not in inspector.ids:
            errors.append(f"Broken internal anchor: {href}")

    for target in inspector.tab_targets:
        if target not in inspector.ids:
            errors.append(f"Broken data-tab target: {target}")

    base_dir = file_path.parent
    for ref in inspector.links + inspector.assets:
        if not ref:
            errors.append("Empty href/src attribute found.")
            continue
        parsed = urlparse(ref)
        if parsed.scheme in ("http", "https", "mailto", "tel", "data", "javascript"):
            continue
        if parsed.scheme == "file":
            local_path = pathlib.Path(unquote(parsed.path.lstrip("/")))
            if not local_path.exists():
                errors.append(f"Broken file:// link: {ref}")
            continue
        rel = unquote(parsed.path)
        if rel and not (base_dir / rel).exists():
            errors.append(f"Missing local asset/link: {ref}")

    if not allow_dark:
        style_blob = "\n".join(inspector.styles)
        for m in DARK_BG_RE.finditer(style_blob):
            code = m.group(1)
            prefix = style_blob[max(0, m.start() - 40) : m.start()]
            if "--bg" in m.group(0) or "body" in prefix.lower():
                if _hex_luminance(code) < 0.35:
                    errors.append(
                        f"Dark page background detected (#{code}); expected light theme."
                    )

    prose = " ".join(inspector.visible_text)
    contrast_hits = CONTRAST_RE.findall(prose)
    if len(contrast_hits) >= 3:
        warnings.append(
            f"Defensive contrast repetition ({len(contrast_hits)} hits): prefer concrete causal statements."
        )

    return {
        "file": str(file_path),
        "title": inspector.title.strip(),
        "ids": len(inspector.ids),
        "anchors_checked": len(inspector.anchors),
        "tabs_checked": len(inspector.tab_targets),
        "links_assets_checked": len(inspector.links) + len(inspector.assets),
        "passed": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
    }


def _find_chromium_executable() -> str | None:
    """Locate a system Chromium/Edge/Chrome binary so Playwright needs no browser download."""
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
        "/usr/bin/google-chrome",
        "/usr/bin/microsoft-edge",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    ]
    for c in candidates:
        if pathlib.Path(c).exists():
            return c
    return None


def render_verify_html(
    file_path: pathlib.Path,
    *,
    screenshot_dir: pathlib.Path | None = None,
    viewports: tuple[tuple[str, int, int], ...] = (("desktop", 1440, 900), ("mobile", 390, 844)),
) -> dict[str, object]:
    """Runtime Layer-3 check via Playwright + headless Edge/Chrome (optional, degrades cleanly)."""
    try:
        from playwright.sync_api import sync_playwright  # type: ignore
    except ImportError:
        return {
            "rendered": False,
            "skipped_reason": "playwright not installed (static checks still enforced)",
            "errors": [],
            "warnings": [],
            "screenshots": [],
        }

    exe = _find_chromium_executable()
    errors: list[str] = []
    warnings: list[str] = []
    screenshots: list[str] = []
    metrics: dict[str, object] = {}

    url = file_path.resolve().as_uri()
    if screenshot_dir is not None:
        screenshot_dir.mkdir(parents=True, exist_ok=True)

    try:
        with sync_playwright() as p:
            launch_kwargs: dict[str, object] = {"headless": True}
            if exe:
                launch_kwargs["executable_path"] = exe
            browser = p.chromium.launch(**launch_kwargs)
            try:
                for label, width, height in viewports:
                    console_errors: list[str] = []
                    page_errors: list[str] = []
                    page = browser.new_page(viewport={"width": width, "height": height})
                    page.on(
                        "console",
                        lambda msg, bucket=console_errors: bucket.append(msg.text)
                        if msg.type == "error"
                        else None,
                    )
                    page.on("pageerror", lambda err, bucket=page_errors: bucket.append(str(err)))
                    page.goto(url, wait_until="load", timeout=15000)

                    # Exercise every interactive tab button so JS tab handlers are runtime-tested
                    tab_count = page.locator("[data-tab]").count()
                    for idx in range(tab_count):
                        page.locator("[data-tab]").nth(idx).click()
                    if tab_count > 0:
                        page.locator("[data-tab]").nth(0).click()

                    layout = page.evaluate(
                        """() => {
                            const doc = document.documentElement;
                            const body = document.body;
                            const bg = getComputedStyle(body).backgroundColor;
                            const overflowX = doc.scrollWidth - window.innerWidth;
                            const brokenImgs = Array.from(document.images)
                                .filter(img => !img.complete || img.naturalWidth === 0)
                                .map(img => img.getAttribute('src') || '<img>');
                            const emptySvgs = Array.from(document.querySelectorAll('svg'))
                                .filter(s => { const r = s.getBoundingClientRect(); return r.width === 0 || r.height === 0; })
                                .length;
                            return {
                                scrollWidth: doc.scrollWidth,
                                innerWidth: window.innerWidth,
                                overflowX,
                                bodyHeight: body.scrollHeight,
                                bodyBg: bg,
                                brokenImgs,
                                emptySvgs,
                                tabCount: document.querySelectorAll('[data-tab]').length
                            };
                        }"""
                    )
                    metrics[label] = layout

                    if console_errors:
                        errors.append(f"[{label}] Browser console errors: {console_errors[:3]}")
                    if page_errors:
                        errors.append(f"[{label}] Uncaught JS page errors: {page_errors[:3]}")
                    if layout["brokenImgs"]:
                        errors.append(f"[{label}] Broken rendered images: {layout['brokenImgs']}")
                    if layout["emptySvgs"] > 0:
                        errors.append(f"[{label}] {layout['emptySvgs']} SVG element(s) rendered with zero size.")
                    if layout["overflowX"] > 12:
                        warnings.append(
                            f"[{label}] Horizontal overflow detected ({layout['overflowX']}px wider than {width}px viewport)."
                        )

                    if screenshot_dir is not None:
                        shot = screenshot_dir / f"{file_path.stem}-{label}.png"
                        page.screenshot(path=str(shot), full_page=(label == "desktop"))
                        screenshots.append(str(shot))
                    page.close()
            finally:
                browser.close()
    except Exception as exc:
        return {
            "rendered": False,
            "skipped_reason": f"Headless browser launch unavailable: {exc}",
            "errors": [],
            "warnings": [f"Runtime render skipped: {exc}"],
            "screenshots": [],
        }

    return {
        "rendered": True,
        "executable": exe or "playwright-bundled",
        "metrics": metrics,
        "screenshots": screenshots,
        "errors": errors,
        "warnings": warnings,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify an HTML deliverable (static + optional runtime render).")
    parser.add_argument("files", nargs="+", type=pathlib.Path)
    parser.add_argument("--allow-dark", action="store_true")
    parser.add_argument("--render", action="store_true", help="Also run headless Playwright/Edge DOM, JS, overflow & screenshot checks.")
    parser.add_argument("--screenshot-dir", type=pathlib.Path, default=None, help="Directory to save desktop/mobile PNG screenshots when --render is set.")
    parser.add_argument("--require-render", action="store_true", help="Fail if runtime browser rendering is unavailable.")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    results = []
    for f in args.files:
        res = verify_html(f, allow_dark=args.allow_dark)
        if args.render and res["passed"]:
            rt = render_verify_html(f, screenshot_dir=args.screenshot_dir)
            res["runtime"] = rt
            res["errors"] = list(res["errors"]) + list(rt["errors"])
            res["warnings"] = list(res["warnings"]) + list(rt["warnings"])
            if args.require_render and not rt.get("rendered"):
                res["errors"].append(rt.get("skipped_reason", "Runtime render unavailable."))
            res["passed"] = len(res["errors"]) == 0
        results.append(res)

    all_passed = all(r["passed"] for r in results)

    if args.json:
        print(json.dumps({"passed": all_passed, "results": results}, indent=2))
    else:
        for r in results:
            tag = "PASS" if r["passed"] else "FAIL"
            rt_info = ""
            if "runtime" in r:
                rt = r["runtime"]
                rt_info = f", rendered={rt.get('rendered')}, shots={len(rt.get('screenshots', []))}"
            print(
                f"[{tag}] {r['file']} (anchors={r.get('anchors_checked', 0)}, tabs={r.get('tabs_checked', 0)}, links/assets={r.get('links_assets_checked', 0)}{rt_info})"
            )
            for err in r["errors"]:
                print(f"  ERROR: {err}")
            for warn in r["warnings"]:
                print(f"  WARN:  {warn}")

    return 0 if all_passed else 1


if __name__ == "__main__":
    sys.exit(main())
