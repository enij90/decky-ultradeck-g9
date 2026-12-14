#!/usr/bin/env python3
"""Legion G7 firmware tool: fetch the official firmware and build the patched one.

The official Lenovo firmware is never stored in this repository: `fetch` downloads it from the same
update server the Legion app uses and checks its hash; `build` applies our patch (only our own bytes,
patches/g7/edits.txt) to the main MCU image G6C_ISP.bin.

  python3 g7fw.py fetch                                          # -> legion-g7_firmware_130.09-2.1.zip (official)
  python3 g7fw.py build legion-g7_firmware_130.09-2.1.zip        # -> legion-g7_firmware_130.50-2.1.zip (patched)
  python3 g7fw.py extract legion-g7_firmware_130.09-2.1.zip DIR  # the three official images, for disassembly

The pad has three chips; only the main one (G6C_ISP.bin) is patched. The patched zip holds it with the
official X3R.bin of the left chip (if the left version in the name did not match the pad, the app
would try that one first) and without the PD image (the app flashes it whenever it is there).

The patched image itself reports 130.50, and the app flashes a zip whose main version differs from the
pad's, not only a higher one. So the official 130.09 zip, as it is, takes a patched pad back to stock.
"""
import argparse
import hashlib
import io
import os
import sys
import urllib.request
import zipfile

NAME = "legion-g7_firmware"
STOCK_VERSION, PATCHED_VERSION = "130.09-2.1", "130.50-2.1"
ZIP_SHA256 = "15d7dea32763f0923a7b462631318e784022ba68fd8ed415126134a12a3867da"
MAIN, LEFT, PD = "G6C_ISP.bin", "X3R.bin", "G6C_ISP(PD).bin"
SHA256 = {
    MAIN: "3e3e3093d24419e64a11576db0559441f5cfe5d6774ea8a1e9d67e4133ae45b3",
    LEFT: "2f0d5e8a9ce90976c5b9b6154ad502685cc5ae6f92bfb7a4b561a76bf9d03709",
}
PATCHED_SHA256 = "109ba65f16783193a91726409aa618bf3c88854d82f07c3af989c6e3c46ac312"
MAX_SIZE = 0x0801E000 - 0x0800B000   # the main image must end before the config page
PATCHES = ("g7",)


def zip_name(version):
    return f"{NAME}_{version}.zip"


def stock_url():
    return f"https://lenovoapi.vgabc.com/firmware/update/x1/download/{zip_name(STOCK_VERSION)}"


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def read_stock(zip_path):
    """Official zip -> {file name: bytes}, every hash checked."""
    raw = open(zip_path, "rb").read()
    if sha256(raw) != ZIP_SHA256:
        sys.exit(f"{zip_path}: not the official {zip_name(STOCK_VERSION)} (sha256 {sha256(raw)})")
    archive = zipfile.ZipFile(io.BytesIO(raw))
    files = {name: archive.read(name) for name in (MAIN, LEFT, PD)}
    for name, want in SHA256.items():
        if sha256(files[name]) != want:
            sys.exit(f"{name} inside the zip does not match the official image")
    return files


def write_zip(path, files):
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in files.items():
            info = zipfile.ZipInfo(name, date_time=(2025, 3, 17, 16, 59, 18))
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, data)


def read_edits(path):
    """Edits file: one `<hex file offset>:<hex bytes>` per line, offsets in G6C_ISP.bin."""
    edits = []
    for line in open(path):
        line = line.split("#", 1)[0].strip()
        if line:
            offset, data = line.split(":")
            edits.append((int(offset, 16), bytes.fromhex(data)))
    return edits


def apply_edits(image, edits):
    """Stock image + edits. An edit may run past the end (the patch grows the image), but only from
    inside it or right after it: no gaps."""
    out = bytearray(image)
    for offset, data in sorted(edits):
        if offset > len(out):
            sys.exit(f"edit at 0x{offset:x} leaves a gap after the end of the image")
        out[offset:offset + len(data)] = data
    if len(out) > MAX_SIZE:
        sys.exit(f"patched image of {len(out)} bytes would reach the config page")
    changed = sum(1 for i, b in enumerate(out) if i >= len(image) or image[i] != b)
    return bytes(out), changed


def default_edits():
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return [os.path.join(repo, "patches", name, "edits.txt") for name in PATCHES]


def cmd_fetch(args):
    print(f"downloading {stock_url()}")
    data = urllib.request.urlopen(stock_url(), timeout=60).read()
    if sha256(data) != ZIP_SHA256:
        sys.exit(f"downloaded file has an unexpected sha256 {sha256(data)}: not saved")
    open(args.out, "wb").write(data)
    print(f"saved {args.out} (sha256 ok)")


def cmd_build(args):
    files = read_stock(args.stock)
    paths = args.edits or default_edits()
    edits = [edit for path in paths for edit in read_edits(path)]
    spans = sorted((offset, offset + len(data)) for offset, data in edits)
    for (_, end), (start, _) in zip(spans, spans[1:]):
        if start < end:
            sys.exit(f"the patches overlap at file offset 0x{start:x}")
    patched, changed = apply_edits(files[MAIN], edits)
    if not args.edits and sha256(patched) != PATCHED_SHA256:
        sys.exit(f"patched image has sha256 {sha256(patched)}, not the expected one: not written")
    out = args.out or zip_name(PATCHED_VERSION)
    write_zip(out, {MAIN: patched, LEFT: files[LEFT]})
    print(f"wrote {out}: {changed} bytes changed, {len(patched)} bytes, {MAIN} sha256 {sha256(patched)}")


def cmd_extract(args):
    files = read_stock(args.stock)
    os.makedirs(args.dir, exist_ok=True)
    for name, data in files.items():
        open(os.path.join(args.dir, name), "wb").write(data)
    print(f"wrote {', '.join(files)} to {args.dir}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("fetch", help="download the official firmware zip and check its hash")
    p.add_argument("--out", default=zip_name(STOCK_VERSION))
    p.set_defaults(func=cmd_fetch)
    p = sub.add_parser("build", help="apply the patch to the official main image")
    p.add_argument("stock")
    p.add_argument("edits", nargs="*", help="for patch development: edits files to apply instead")
    p.add_argument("--out")
    p.set_defaults(func=cmd_build)
    p = sub.add_parser("extract", help="write the three official images to a folder")
    p.add_argument("stock")
    p.add_argument("dir")
    p.set_defaults(func=cmd_extract)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
