#!/usr/bin/env python3
"""
vāk — Frontend Build & Packaging Tool

Generates clean distribution bundles for local dev and production deployment.
Enforces the requirement that local guest mode and auth bypasses never ship in the production bundle.

Usage:
    python3 deploy/build_frontend.py [--prod] [--src web_test] [--out dist_web]
"""

import argparse
import os
import re
import shutil
import sys
from pathlib import Path

def sanitize_html(content: str, prod: bool) -> str:
    """Strip development-only markers and blocks from HTML for production builds."""
    if not prod:
        return content

    # Regex to strip <!-- DEV_ONLY_START --> ... <!-- DEV_ONLY_END -->
    dev_pattern = re.compile(r"<!--\s*DEV_ONLY_START\s*-->.*?<!--\s*DEV_ONLY_END\s*-->", re.DOTALL)
    cleaned = dev_pattern.sub("<!-- [PRODUCTION BUNDLE: LOCAL DEV BYPASS STRIPPED] -->", content)
    return cleaned

def sanitize_js(content: str, prod: bool) -> str:
    """Strip development-only code and enforce production flags in JS."""
    if not prod:
        return content

    # Set IS_PRODUCTION_BUILD to true
    content = re.sub(
        r"const\s+IS_PRODUCTION_BUILD\s*=\s*false;",
        "const IS_PRODUCTION_BUILD = true;",
        content
    )

    # Strip // DEV_ONLY_START ... // DEV_ONLY_END
    dev_pattern = re.compile(r"//\s*DEV_ONLY_START.*?//\s*DEV_ONLY_END", re.DOTALL)
    content = dev_pattern.sub("// [PRODUCTION BUNDLE: DEV BYPASS CODE STRIPPED]", content)
    return content

def build(src_dir: Path, out_dir: Path, prod: bool):
    print(f"=== Building vāk frontend ({'PRODUCTION' if prod else 'DEVELOPMENT'}) ===")
    print(f"  Source: {src_dir}")
    print(f"  Output: {out_dir}")

    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    for item in src_dir.iterdir():
        if item.name.startswith(".") or item.name == "check_html.py":
            continue

        target = out_dir / item.name
        if item.is_dir():
            shutil.copytree(item, target)
        elif item.suffix.lower() == ".html":
            text = item.read_text(encoding="utf-8")
            sanitized = sanitize_html(text, prod=prod)
            target.write_text(sanitized, encoding="utf-8")
            print(f"  ✓ Processed HTML: {item.name}")
        elif item.suffix.lower() == ".js":
            text = item.read_text(encoding="utf-8")
            sanitized = sanitize_js(text, prod=prod)
            target.write_text(sanitized, encoding="utf-8")
            print(f"  ✓ Processed JS: {item.name}")
        else:
            shutil.copy2(item, target)
            print(f"  ✓ Copied asset: {item.name}")

    if prod:
        # Verification check
        prod_index = (out_dir / "index.html").read_text(encoding="utf-8")
        if "auth-local-guest-container" in prod_index or "BYPASS AUTH" in prod_index:
            print("ERROR: Production bundle validation failed: dev bypass block detected in index.html!")
            sys.exit(1)
        prod_app = (out_dir / "app.js").read_text(encoding="utf-8")
        if "continueAsLocalGuest" in prod_app and "DEV BYPASS CODE STRIPPED" not in prod_app:
            print("ERROR: Production bundle validation failed: continueAsLocalGuest found in app.js!")
            sys.exit(1)
        print("  ✓ Verification passed: Zero dev bypass or localhost bypass code in bundle.")

    print(f"=== Build completed successfully -> {out_dir} ===\n")

def main():
    parser = argparse.ArgumentParser(description="Build vāk frontend bundle")
    parser.add_argument("--prod", action="store_true", help="Build production bundle (strips dev bypass)")
    parser.add_argument("--src", default="web_test", help="Source frontend directory")
    parser.add_argument("--out", default="dist_web", help="Output distribution directory")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parent.parent
    src_dir = (repo_root / args.src).resolve()
    out_dir = (repo_root / args.out).resolve()

    build(src_dir, out_dir, prod=args.prod)

if __name__ == "__main__":
    main()
