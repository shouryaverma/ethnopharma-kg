#!/usr/bin/env python3
"""
Build a self-contained static GitHub Pages bundle for the EthnoPharma Knowledge Graph Web Explorer.

The static build runs 100% client-side in the browser using WebAssembly SQLite (sql.js)
directly against data/ethnopharma.db with zero backend server required.
"""

import argparse
import hashlib
import re
import shutil
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_SRC = BASE_DIR / "api" / "static"
DB_SRC = BASE_DIR / "data" / "ethnopharma.db"
DEFAULT_OUT = BASE_DIR / "_site"


def _file_hash(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()[:10]


def build_static_site(out_dir: Path, db_path: Path = DB_SRC) -> Path:
    if not db_path.exists():
        raise FileNotFoundError(f"SQLite database not found at {db_path}. Run `python db/init_db.py` first.")

    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "data").mkdir(parents=True, exist_ok=True)

    # Copy frontend assets and compute cache-busting hashes
    hashes = {}
    for fname in ("styles.css", "static_engine.js", "app.js"):
        src = STATIC_SRC / fname
        shutil.copy2(src, out_dir / fname)
        hashes[fname] = _file_hash(src)

    # Copy enriched SQLite database
    db_dest = out_dir / "data" / "ethnopharma.db"
    shutil.copy2(db_path, db_dest)
    db_hash = _file_hash(db_dest)

    # Transform index.html for relative GitHub Pages subpath hosting + cache-busting + static mode metadata
    html = (STATIC_SRC / "index.html").read_text(encoding="utf-8")
    html = html.replace('href="/static/styles.css"', f'href="./styles.css?v={hashes["styles.css"]}"')
    html = html.replace('src="/static/static_engine.js"', f'src="./static_engine.js?v={hashes["static_engine.js"]}"')
    html = html.replace('src="/static/app.js"', f'src="./app.js?v={hashes["app.js"]}"')
    html = html.replace('href="/static/', 'href="./')
    html = html.replace('src="/static/', 'src="./')
    html = html.replace(
        '<meta name="viewport" content="width=device-width, initial-scale=1.0" />',
        (
            '<meta name="viewport" content="width=device-width, initial-scale=1.0" />\n'
            '  <meta name="ethnopharma-mode" content="static" />\n'
            f'  <meta name="ethnopharma-db-url" content="./data/ethnopharma.db?v={db_hash}" />'
        ),
        1,
    )
    # Remove FastAPI-only /docs link in static mode so there are zero broken links on GitHub Pages
    html = re.sub(
        r'\s*<a class="sidebar-action-link" href="/docs"[^>]*>.*?</a>',
        "",
        html,
        flags=re.DOTALL,
    )
    (out_dir / "index.html").write_text(html, encoding="utf-8")

    # Disable Jekyll processing on GitHub Pages
    (out_dir / ".nojekyll").write_text("", encoding="utf-8")
    return out_dir


def main():
    parser = argparse.ArgumentParser(description="Build static GitHub Pages bundle for EthnoPharma Knowledge Graph.")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="Output directory (default: _site)")
    parser.add_argument("--db", default=str(DB_SRC), help="Path to SQLite database (default: data/ethnopharma.db)")
    args = parser.parse_args()
    out = build_static_site(Path(args.out), Path(args.db))
    print(f"[OK] Built static GitHub Pages site in {out}")


if __name__ == "__main__":
    main()
