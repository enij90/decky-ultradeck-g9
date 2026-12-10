#!/usr/bin/env python3
"""Zip the built plugin for Decky's "install from file": ultradeck-g9-<version>.zip with an ultradeck-g9/ folder.

Run after `corepack pnpm run build`, from the repository root: python3 tools/package.py
"""
import json
import os
import sys
import zipfile

FOLDER = "ultradeck-g9"
FILES = ["dist/index.js", "main.py", "plugin.json", "package.json", "LICENSE", "README.md"]


def main():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    os.chdir(root)
    if not os.path.exists("dist/index.js"):
        sys.exit("dist/index.js is missing: run `corepack pnpm run build` first")
    version = json.load(open("package.json"))["version"]
    modules = sorted(f"py_modules/{name}" for name in os.listdir("py_modules") if name.endswith(".py"))
    # The firmware patches (our own bytes only; the Lenovo firmware is downloaded when needed).
    modules += sorted(f"patches/{name}/edits.txt" for name in os.listdir("patches"))
    out = f"{FOLDER}-{version}.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for path in FILES + modules:
            z.write(path, f"{FOLDER}/{path}")
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
