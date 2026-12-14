#!/usr/bin/env python3
"""Plane-0 deterministic HTML deliverable verifier (stdlib only).

Checks same-page anchors, interactive tab targets, local file links/images,
empty/placeholder links, light-theme compliance, and defensive contrast repetition.
Exit 0 on pass, exit 1 on any hard error.
"""

from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager, ExitStack
import hashlib
import json
import os
import pathlib
import re
import shutil
import sys
from html.parser import HTMLParser
from urllib.parse import unquote, urljoin, urlparse
from urllib.request import url2pathname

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
        self.base_href: str | None = None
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
        if tag == "base" and "href" in d and self.base_href is None:
            self.base_href = d["href"].strip()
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

    for target in inspector.tab_targets:
        if target not in inspector.ids:
            errors.append(f"Broken data-tab target: {target}")

    page_url = file_path.resolve().as_uri()
    base_url = urljoin(page_url, inspector.base_href or "")
    md_refs: list[str] = []
    md_targets: set[pathlib.Path] = set()
    for ref, is_anchor in ([(r, True) for r in inspector.anchors + inspector.links]
                           + [(r, False) for r in inspector.assets]):
        if not ref:
            errors.append("Empty href/src attribute found.")
            continue
        parsed = urlparse(urljoin(base_url, ref))
        if ref.startswith("//") or parsed.scheme != "file" or parsed.netloc not in ("", "localhost"):
            continue
        local_path = pathlib.Path(url2pathname(parsed.path))
        if is_anchor and unquote(urlparse(ref).path).lower().endswith(".md"):
            md_refs.append(ref)
            md_targets.add(local_path)
        if not local_path.exists():
            errors.append(f"Missing local asset/link: {ref}")
        elif is_anchor and ref.startswith("#") and local_path == file_path.resolve():
            if ref == "#":
                errors.append("Dead placeholder anchor href='#' found.")
            elif unquote(parsed.fragment) not in inspector.ids:
                errors.append(f"Broken same-page anchor: {ref}")
    if md_refs:
        samples = ", ".join(list(dict.fromkeys(md_refs))[:3])
        warnings.append(f"Local raw Markdown links detected ({len(md_refs)} link(s), "
                        f"{len(md_targets)} unique targets; e.g. {samples}): "
                        "convert to HTML routes or remove before publishing.")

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
    for name in ("chromium", "chromium-browser", "google-chrome", "chrome", "msedge"):
        if exe := shutil.which(name):
            return exe
    if os.name == "nt":
        for key in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
            if root := os.environ.get(key):
                for pattern in ("*/Edge/Application/msedge.exe", "*/Chrome/Application/chrome.exe"):
                    if exe := next(pathlib.Path(root).glob(pattern), None):
                        return str(exe)
    if sys.platform == "darwin":
        for pattern in ("*Chrome.app/Contents/MacOS/*Chrome", "*Edge.app/Contents/MacOS/*Edge"):
            if exe := next(pathlib.Path("/Applications").glob(pattern), None):
                return str(exe)
    if sys.platform.startswith("linux"):
        if exe := next(pathlib.Path("/opt").glob("*/msedge/msedge"), None):
            return str(exe)
    return None


@contextmanager
def _browser_session():
    """Only import, driver startup and browser launch failures are skippable."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        yield None, f"Playwright unavailable: {exc}"
        return
    try:
        p = sync_playwright().start()
    except Exception as exc:
        yield None, f"Playwright driver unavailable: {exc}"
        return
    try:
        executable = _find_chromium_executable()
        try:
            browser = p.chromium.launch(headless=True, executable_path=executable)
        except Exception as exc:
            yield None, f"Headless browser launch unavailable: {exc}"
            return
        try:
            yield browser, executable or "playwright-bundled"
        finally:
            browser.close()
    finally:
        p.stop()


def _skipped(reason):
    return {"rendered": False, "skipped_reason": reason, "errors": [],
            "warnings": [reason], "screenshots": []}


_LAYOUT = """() => {
    const doc = document.documentElement;
    return {
        scrollWidth: doc.scrollWidth,
        innerWidth: window.innerWidth,
        overflowX: doc.scrollWidth - window.innerWidth,
        bodyHeight: Math.max(document.body.scrollHeight, document.documentElement.scrollHeight),
        bodyBg: getComputedStyle(document.body).backgroundColor,
        brokenImgs: Array.from(document.images)
            .filter(img => !img.complete || img.naturalWidth === 0)
            .map(img => img.getAttribute('src') || '<img>'),
        emptySvgs: Array.from(document.querySelectorAll('svg'))
            .filter(s => {const r = s.getBoundingClientRect(); return !r.width || !r.height;}).length,
        tabCount: document.querySelectorAll('[data-tab]').length
    };
}"""


def _capture(page, path, *, full_page, timeout):
    try:
        destination = {"path": str(path)} if path else {}
        page.screenshot(**destination, full_page=full_page, timeout=timeout)
    except Exception:
        if path:
            path.unlink(missing_ok=True)
        raise


def render_verify_html(
    file_path: pathlib.Path,
    *,
    screenshot_dir: pathlib.Path | None = None,
    max_height: int = 15000,
    browser=None,
    capture_stem: str | None = None,
    viewports: tuple[tuple[str, int, int], ...] = (("desktop", 1440, 900), ("mobile", 390, 844)),
) -> dict[str, object]:
    """Use a fresh page and isolated context per viewport; callers may share a browser."""
    if browser is None:
        with _browser_session() as (owned, info):
            if owned is None:
                return _skipped(info)
            result = render_verify_html(file_path, screenshot_dir=screenshot_dir, browser=owned,
                                        capture_stem=capture_stem, max_height=max_height, viewports=viewports)
            result["executable"] = info
            return result
    errors: list[str] = []
    warnings: list[str] = []
    screenshots: list[str] = []
    metrics: dict[str, object] = {}

    url = file_path.resolve().as_uri()
    stem = capture_stem or file_path.stem
    for label, width, height in viewports:
        page = None
        console_errors, page_errors = [], []
        try:
            page = browser.new_page(viewport={"width": width, "height": height})
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.goto(url, wait_until="load", timeout=15000)
            tabs = page.locator("[data-tab]")
            count = tabs.count()
            def inspect_layout(name):
                layout = page.evaluate(_LAYOUT)
                if layout["brokenImgs"]:
                    errors.append(f"[{name}] Broken rendered images: {layout['brokenImgs']}")
                if layout["emptySvgs"]:
                    errors.append(f"[{name}] {layout['emptySvgs']} SVG element(s) rendered with zero size.")
                if layout["overflowX"] > 12:
                    warnings.append(f"[{name}] Horizontal overflow detected ({layout['overflowX']}px wider than {width}px viewport).")
                if label == "desktop" and max_height > 0 and layout["bodyHeight"] > max_height:
                    warnings.append(f"[{name}] Excessively tall page ({layout['bodyHeight']}px > {max_height}px): "
                                    "consider tabs or collapsible sections.")
                return layout

            metrics[label] = inspect_layout(label)
            if count:
                tab_metrics = []
                for idx in range(count):
                    tab = tabs.nth(idx)
                    tab.click(timeout=5000)
                    tab_metrics.append(inspect_layout(f"{label} tab {tab.get_attribute('data-tab')}"))
                metrics[label]["tabs"] = tab_metrics
                page.reload(wait_until="load", timeout=15000)
                page.evaluate("window.scrollTo({top: 0, left: 0, behavior: 'instant'})")

            shot = None
            if screenshot_dir is not None:
                screenshot_dir.mkdir(parents=True, exist_ok=True)
                suffix = "desktop-viewport" if label == "desktop" else label
                shot = screenshot_dir / f"{stem}-{suffix}.png"
            try:
                _capture(page, shot, full_page=False, timeout=10000)
                if shot:
                    screenshots.append(str(shot))
            except Exception as exc:
                errors.append(f"[{label}] Viewport paint failed: {exc}")
            if screenshot_dir is not None and label == "desktop":
                full = screenshot_dir / f"{stem}-desktop.png"
                try:
                    _capture(page, full, full_page=True, timeout=15000)
                    screenshots.append(str(full))
                except Exception as exc:
                    detail = (str(exc).splitlines() or [type(exc).__name__])[0]
                    height_px = metrics[label]["bodyHeight"]
                    warnings.append(f"[desktop] Full-page screenshot failed/timed out (height={height_px}px): {detail}")
        except Exception as exc:
            errors.append(f"[{label}] Render check failed: {exc}")
        finally:
            if page is not None:
                try:
                    page.close()  # new_page owns its browser context
                except Exception as exc:
                    errors.append(f"[{label}] Closing page failed: {exc}")
            if console_errors:
                errors.append(f"[{label}] Browser console errors: {console_errors[:3]}")
            if page_errors:
                errors.append(f"[{label}] Uncaught JS page errors: {page_errors[:3]}")

    return {
        "rendered": True,
        "metrics": metrics,
        "screenshots": screenshots,
        "errors": errors,
        "warnings": warnings,
    }


def _capture_stems(files):
    counts = Counter(f.stem.casefold() for f in files)
    reserved = set(counts)
    for path in files:
        stem = path.stem
        if counts[stem.casefold()] > 1:
            prefix = hashlib.sha256(str(path.resolve()).encode()).hexdigest()[:8]
            stem = f"{prefix}-{path.stem}"
            while stem.casefold() in reserved:
                stem = "_" + stem
            reserved.add(stem.casefold())
        yield stem


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify an HTML deliverable (static + optional runtime render).")
    parser.add_argument("files", nargs="+", type=pathlib.Path)
    parser.add_argument("--allow-dark", action="store_true")
    parser.add_argument("--render", action="store_true", help="Also run headless Playwright/Edge DOM, JS, overflow & screenshot checks.")
    parser.add_argument("--screenshot-dir", type=pathlib.Path, default=None, help="Directory to save desktop/mobile PNG screenshots when --render is set.")
    parser.add_argument("--require-render", action="store_true", help="Fail if runtime browser rendering is unavailable.")
    parser.add_argument("--max-height", type=int, default=15000, help="Warn above this desktop height (px); 0 disables.")
    parser.add_argument("--strict-warnings", action="store_true", help="Fail on warnings as well as errors.")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    results = []
    if args.max_height < 0:
        parser.error("--max-height must be non-negative")
    render = args.render or args.require_render
    with ExitStack() as stack:
        if render:
            browser, info = stack.enter_context(_browser_session())
        for f, stem in zip(args.files, _capture_stems(args.files)):
            res = verify_html(f, allow_dark=args.allow_dark)
            if render and f.is_file():
                rt = (_skipped(info) if browser is None else render_verify_html(
                    f, screenshot_dir=args.screenshot_dir, browser=browser,
                    capture_stem=stem, max_height=args.max_height))
                if browser is not None:
                    rt["executable"] = info
                res["runtime"] = rt
                res["errors"].extend(rt["errors"])
                res["warnings"].extend(rt["warnings"])
                if args.require_render and not rt["rendered"]:
                    res["errors"].append(rt["skipped_reason"])
            res["passed"] = not res["errors"] and not (args.strict_warnings and res["warnings"])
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
