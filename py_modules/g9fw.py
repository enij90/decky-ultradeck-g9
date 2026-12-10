#!/usr/bin/env python3
"""Legion G9 firmware tool: fetch the official firmware, make a recovery zip, build patched images.

The official Lenovo firmware is never stored in this repository: `fetch` downloads it from the same
update server the Legion app uses and checks its hash; `build` applies our patches (only our own bytes)
on top of it: per-LED lighting and the buttons, always together.

  python3 g9fw.py fetch                                  # -> legion-g9_firmware_0.48.zip (official)
  python3 g9fw.py build legion-g9_firmware_0.48.zip      # -> legion-g9_firmware_0.50.zip (patched)
  python3 g9fw.py recovery legion-g9_firmware_0.48.zip   # -> legion-g9_firmware_0.49.zip (stock, renamed)
  python3 g9fw.py decrypt legion-g9_firmware_0.48.zip ota_plain.bin

G9 2026 (USB 3537:1136): add --model 2026 before the command. It uses the patches whose folder ends in
2026 (the code has moved, so the 2025 patches must never be applied to it):

  python3 g9fw.py --model 2026 fetch                     # -> legion-g9-2026_firmware_0.10.zip (official)
  python3 g9fw.py --model 2026 build legion-g9-2026_firmware_0.10.zip   # -> legion-g9-2026_firmware_0.50.zip

For patch development, `build` also takes a version and a list of edits files after the zip.

The Legion app flashes any zip named legion-g9_firmware_<version>.zip with an ota.bin inside, from
the phone's Download/legion folder ("Local file"). The controller always reports 0.48 (2026: 0.10), so
any version above that is accepted, including the stock image renamed to 0.49 (recovery).
"""
import argparse
import hashlib
import io
import os
import sys
import urllib.request
import zipfile

# Official images. The 2026 one (USB 3537:1136) uses the same app-zone cipher.
MODELS = {
    "2025": dict(name="legion-g9", version="0.48", recovery="0.49", patches=("perled", "paddles"),
                 zip_sha256="d5d8e764fafc6b7034f17957d33d83dd94f7206cc54711e7ad06ce78c3deedb8",
                 ota_sha256="300a799883d8aafe83e3f22d8ea841b3a359176f8e41d4f6cd31a7f2fb4bb7fb",
                 ota_size=0x40000),
    "2026": dict(name="legion-g9-2026", version="0.10", recovery="0.11",
                 patches=("perled2026", "paddles2026"),
                 zip_sha256="2cd51bcd7fc9526c9c95b4fb70397e39fa6cf3d2d70dae44d99bdbef2f466ccd",
                 ota_sha256="3b3f0b6ebd3a54af29b8454487606046439f157430dc3fd9da4e8d188651957d",
                 ota_size=0x3F000),
}
M = MODELS["2025"]


def zip_name(version):
    return f"{M['name']}_firmware_{version}.zip"


def stock_url():
    return f"https://lenovoapi.vgabc.com/firmware/update/x1/download/{zip_name(M['version'])}"

# SFC encryption of the app zone (from file offset 0x4000), 32-byte blocks. Key = 0x2496 ^ index,
# index = offset >> 2, except in the even 16 KiB segments from 0x8000 on, where index is
# (offset >> 2) - 0x2000. The loader zone below 0x4000 uses another cipher and is never touched.
POLY = 0x1021
SFC_KEY = 0x2496
APP0 = 0x4000


def _keystream_xor(block, key):
    state, out = key, bytearray(len(block))
    for i, byte in enumerate(block):
        out[i] = byte ^ (state & 0xFF)
        state = ((state << 1) & 0xFFFF) ^ (POLY if state & 0x8000 else 0)
    return bytes(out)


def key_index(offset):
    index = offset >> 2
    if offset >= 0x8000 and (offset >> 14) % 2 == 0:
        index -= 0x2000
    return index & 0xFFFF


def sfc_block(block, offset):
    """Encrypt or decrypt (same operation) the 32-byte block at file offset `offset`."""
    return _keystream_xor(block, (SFC_KEY ^ key_index(offset)) & 0xFFFF)


def decrypt(ota):
    plain = bytearray(ota)
    for offset in range(APP0, len(ota), 32):
        plain[offset:offset + 32] = sfc_block(ota[offset:offset + 32], offset)
    return plain


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def read_stock(zip_path):
    raw = open(zip_path, "rb").read()
    if sha256(raw) != M["zip_sha256"]:
        sys.exit(f"{zip_path}: not the official {zip_name(M['version'])} (sha256 {sha256(raw)})")
    ota = zipfile.ZipFile(io.BytesIO(raw)).read("ota.bin")
    if sha256(ota) != M["ota_sha256"] or len(ota) != M["ota_size"]:
        sys.exit("ota.bin inside the zip does not match the official image")
    return ota


def write_zip(path, ota):
    info = zipfile.ZipInfo("ota.bin", date_time=(2025, 5, 30, 11, 23, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(info, ota)


def read_edits(path):
    """Edits file: one `<hex file offset>:<hex bytes>` per line, offsets in the decrypted image."""
    edits = []
    for number, line in enumerate(open(path), 1):
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        offset, data = line.split(":")
        edits.append((int(offset, 16), bytes.fromhex(data)))
        if edits[-1][0] < APP0:
            sys.exit(f"{path}:{number}: offset below the app zone")
    return edits


def apply_edits(ota, edits):
    plain = decrypt(ota)
    expected = bytearray(plain)
    for offset, data in edits:
        expected[offset:offset + len(data)] = data
    out = bytearray(ota)
    blocks = sorted({(offset + i) & ~31 for offset, data in edits for i in range(len(data))})
    for block in blocks:
        out[block:block + 32] = sfc_block(bytes(expected[block:block + 32]), block)
    # Checks: the new image decrypts to stock + edits, nothing else moved, loader untouched.
    if decrypt(bytes(out)) != expected:
        sys.exit("internal error: patched image does not decrypt to the intended bytes")
    if out[:APP0] != ota[:APP0]:
        sys.exit("internal error: loader zone changed")
    changed = sum(1 for a, b in zip(plain, expected) if a != b)
    return bytes(out), changed, len(blocks)


def cmd_fetch(args):
    print(f"downloading {stock_url()}")
    data = urllib.request.urlopen(stock_url(), timeout=60).read()
    if sha256(data) != M["zip_sha256"]:
        sys.exit(f"downloaded file has an unexpected sha256 {sha256(data)}: not saved")
    open(args.out, "wb").write(data)
    print(f"saved {args.out} (sha256 ok)")


def cmd_recovery(args):
    ota = read_stock(args.stock)
    out = args.out or zip_name(M["recovery"])
    write_zip(out, ota)
    print(f"wrote {out}: official {M['version']} image, unchanged")


def cmd_build(args):
    ota = read_stock(args.stock)
    if not args.edits:
        repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        args.edits = [os.path.join(repo, "patches", name, "edits.txt") for name in M["patches"]]
    for path in args.edits:
        folder = os.path.basename(os.path.dirname(os.path.abspath(path)))
        if folder.endswith("2026") != (args.model == "2026"):
            sys.exit(f"{path}: patch for the other G9 model (2026 patches live in folders ending in 2026)")
    edits = [edit for path in args.edits for edit in read_edits(path)]
    spans = sorted((offset, offset + len(data)) for offset, data in edits)
    for (_, end), (start, _) in zip(spans, spans[1:]):
        if start < end:
            sys.exit(f"the patches overlap at file offset 0x{start:x}")
    if spans and spans[-1][1] > len(ota):
        sys.exit("an edit runs past the end of the image")
    patched, changed, blocks = apply_edits(ota, edits)
    out = args.out or zip_name(args.version)
    write_zip(out, patched)
    print(f"wrote {out}: {changed} bytes changed in {blocks} blocks, ota.bin sha256 {sha256(patched)}")


def cmd_decrypt(args):
    ota = read_stock(args.stock) if args.stock.endswith(".zip") else open(args.stock, "rb").read()
    open(args.out, "wb").write(decrypt(ota))
    print(f"wrote {args.out} (app zone decrypted, loader zone as is)")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--model", choices=sorted(MODELS), default="2025",
                        help="controller: 2025 (USB 3537:1134, default) or 2026 (USB 3537:1136)")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("fetch", help="download the official firmware zip and check its hash")
    p.add_argument("--out")
    p.set_defaults(func=cmd_fetch)
    p = sub.add_parser("recovery", help="make the stock recovery zip (official image named 0.49, 2026: 0.11)")
    p.add_argument("stock")
    p.add_argument("--out")
    p.set_defaults(func=cmd_recovery)
    p = sub.add_parser("build", help="apply the patches (per-LED + buttons) to the official image")
    p.add_argument("stock")
    p.add_argument("version", nargs="?", default="0.50",
                   help="version in the zip name, above the stock one (default 0.50)")
    p.add_argument("edits", nargs="*", help="for patch development: edits files to apply instead")
    p.add_argument("--out")
    p.set_defaults(func=cmd_build)
    p = sub.add_parser("decrypt", help="write the decrypted image (for disassembly)")
    p.add_argument("stock", help="official zip, or a raw ota.bin")
    p.add_argument("out")
    p.set_defaults(func=cmd_decrypt)
    args = parser.parse_args()
    global M
    M = MODELS[args.model]
    if args.command == "fetch" and not args.out:
        args.out = zip_name(M["version"])
    if getattr(args, "version", None) is not None:
        try:
            if float(args.version) <= float(M["version"]):
                sys.exit(f"version must be above {M['version']}, or the Legion app will not flash it")
        except ValueError:
            sys.exit("version must be a plain number like 0.50 (the Legion app does not accept letters)")
    args.func(args)


if __name__ == "__main__":
    main()
