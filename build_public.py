"""Assemble the competition site without touching the local admin frontend."""
from pathlib import Path
from shutil import copytree, copy2
import re
import sys

root = Path(__file__).resolve().parent
out = root / "dist" / "public"
if out.exists():
    sys.exit("Output exists. Move dist/public aside before building again.")
out.mkdir(parents=True)
for folder in ("assets", "css"):
    copytree(root/"frontend"/folder, out/folder)
for file in ("favicon.ico", "favicon.svg", "asset-versions.json"):
    copy2(root/"frontend"/file, out/file)
copytree(root/"miaoda", out, dirs_exist_ok=True)
pages = list(out.rglob("*.html"))
assert len(pages) == 13
assert not (out/"admin").exists()
for file in pages + list(out.rglob("*.js")):
    content = file.read_text(encoding="utf-8")
    assert not re.search("待核实|未核实|未能核实", content), file
    if file.suffix == ".html":
        for link in re.findall(r'(?:href|src)="([^"#?]+)', content):
            if link.startswith(("https:", "http:", "/api/", "data:", "mailto:", "//")):
                continue
            target = out/link[1:] if link.startswith("/") else file.parent/link
            if target.suffix and not target.is_file():
                raise FileNotFoundError(f"{file.name}: {link}")
print(f"{len(pages)} pages ready in {out}")
