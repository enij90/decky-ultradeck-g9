#!/usr/bin/env python3
"""Flash a G9 firmware image from a computer, without the Legion app (G9 2025 and G9 2026).

The G9's bootloader (Jieli user_boot) takes firmware updates over USB HID. This is the same
protocol the Legion app uses, as documented by mizasquare for the G9 2026
(https://github.com/mizasquare/legion-g9_2026-firmware, docs/pc-flasher-notes.md); the G9 2025
bootloader is the same code. This file is an independent implementation of that protocol.

  1. The running controller (vendor HID interface, usage page 0xFF7A) gets `03 01` and restarts
     into its bootloader: 3537:2002 "Legion Gaming Controller G9_DFU" (2025) or 3537:2003 (2026).
     This needs the controller in its Legion/Android USB mode (blue light).
  2. The bootloader (usage page 0xFF00) takes 64-byte packets: C0 init -> update zone, C4 block
     CRCs, C2 erase, C3 write (41 bytes a packet), CA leave.

Safety:
  - the image must be a full G9 ota.bin with the stock loader zone and the stock encrypted app
    header of its model (rejects decrypted working files and images for the other model), and the
    controller must be that model
  - the update zone the bootloader reports must be the expected one, or nothing is erased
  - only blocks that differ are rewritten. Block 0 (it holds the app header the bootloader checks
    before starting the app) is erased first and written last, its first 41 bytes at the very end:
    if the update is cut at any point, the controller either runs the old firmware or stays in the
    bootloader, where this tool can flash it again. Never a valid header over half-written code.
  - nothing below the update zone can be written: the loader zone is out of reach of the protocol

This does not rescue a controller whose firmware no longer starts: step 1 needs a running firmware.
That case needs the Jieli download mode (MaskROM), see docs/recovery.md.

  python3 g9flash.py probe                      list G9 HID interfaces (sends nothing)
  python3 g9flash.py switch --yes               restart the controller into its bootloader
  python3 g9flash.py flash FW.zip [--switch]    flash (asks before erasing anything)
  python3 g9flash.py reboot                     leave the bootloader without flashing
  python3 g9flash.py dryrun FW.zip [--current OLD.zip]   simulate a flash, power cuts included
  python3 g9flash.py selftest

On Linux it talks to /dev/hidraw* directly (needs root, or write access to the node); elsewhere it
needs the `hidapi` Python package (pip install hidapi).
"""
import argparse
import glob
import hashlib
import os
import random
import select
import struct
import sys
import time
import zipfile

VID = 0x3537
MODELS = {
    "2025": dict(app=0x1134, dfu=0x2002, size=0x40000,
                 loader="8295fc77dc38c0850466911aa7485d07e05d737065375bcf67059ea4e8087f78",
                 head="90409e8b2307cd7a173c3c5f3da29a174f2cc80ec317aff577198784ae94d7af"),
    "2026": dict(app=0x1136, dfu=0x2003, size=0x3F000,
                 loader="215df937f172ce2305e57811779bb13bfc17f9ed0c2a98127dfb1aa3f41a29f3",
                 head="bf0e969a2307cd7a27213c5f3da29a174f2cc80ec317aff577198784ae94d7af"),
}
PAGE_APP, PAGE_DFU = 0xFF7A, 0xFF00
APP_ZONE = 0x4000                       # file offset of the update zone (app directory)
ZONE_FLASH = 0x1000                     # where the bootloader says it lives in flash
ALIGNS = (0x1000, 0x100)
KEY = bytes.fromhex("4e61bc00")         # XOR key over cmd .. payload
INIT, CHECK, ERASE, WRITE, CRC, LEAVE = 0xC0, 0xC1, 0xC2, 0xC3, 0xC4, 0xCA
CHUNK = 41                              # data bytes per write packet, as the app


def crc16(data, crc=0):
    """CRC-16/XMODEM."""
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def xor(buf, start, count):
    for i in range(count):
        buf[start + i] ^= KEY[i % 4]


def packet(cmd, payload=b""):
    """AA 55, length (payload + 2), then cmd, status 0, payload (XORed), CRC16, zero padding."""
    length = len(payload) + 2
    if length + 6 > 64:
        raise ValueError("payload too long")
    buf = bytearray(64)
    buf[0:4] = b"\xaa\x55" + struct.pack("<H", length)
    buf[4] = cmd
    buf[6:6 + len(payload)] = payload
    xor(buf, 4, length)
    buf[4 + length:6 + length] = struct.pack("<H", crc16(buf[:4 + length]))
    return bytes(buf)


def unpack(raw):
    """Reply -> (cmd, status, 58 payload bytes)."""
    if raw is None or len(raw) < 64:
        raise IOError("no or short reply from the bootloader")
    buf = bytearray(raw[:64])
    xor(buf, 4, 60)
    if buf[:2] != b"\xaa\x55":
        raise IOError(f"bad reply {bytes(buf[:8]).hex()}")
    return buf[4], buf[5], bytes(buf[6:])


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def read_image(path):
    """A full G9 ota.bin (or a zip holding one) -> (bytes, model). Refuses anything else."""
    if zipfile.is_zipfile(path):
        data = zipfile.ZipFile(path).read("ota.bin")
    else:
        data = open(path, "rb").read()
    if data[4:8] != b"XJG9" or data[0x10:0x1C] != b"AC695X_TRANS":
        sys.exit(f"{path}: not a G9 ota.bin")
    for model, m in MODELS.items():
        if len(data) == m["size"] and sha256(data[:APP_ZONE]) == m["loader"]:
            if data[APP_ZONE:APP_ZONE + 32].hex() != m["head"]:
                sys.exit(f"{path}: the app header at 0x4000 is not the stock encrypted one "
                         "(a decrypted file?): refusing")
            return data, model
    sys.exit(f"{path}: the loader zone is not a stock G9 2025 or 2026 one: refusing")


class Bootloader:
    """Host side of the protocol over a transport with xfer(packet, reply) -> 64 bytes or None."""

    def __init__(self, link, log=print):
        self.link, self.log = link, log

    def call(self, cmd, payload=b"", reply=True):
        raw = self.link.xfer(packet(cmd, payload), reply)
        if not reply:
            return None
        rcmd, status, data = unpack(raw)
        if rcmd != cmd:
            raise IOError(f"reply to {cmd:#x} is for {rcmd:#x}")
        if status:
            raise IOError(f"command {cmd:#x} failed with status {status}")
        return data

    def init(self):
        name = b"app_dir_head".ljust(16, b"\0") + b"\0"
        for attempt in range(5):
            try:
                data = self.call(INIT, name)
                addr, length, offset, align = struct.unpack_from("<4I", data)
                if attempt:
                    # Right after the switch the first reply can come late: the retry then reads
                    # it, and its own reply would be taken as the answer to the next command.
                    self.drain()
                return dict(addr=addr, length=length, offset=offset, align=align)
            except IOError as e:
                self.log(f"init: {e}, retrying")
                time.sleep(0.2)
        raise IOError("the bootloader does not answer init")

    def drain(self):
        """Throw away replies still on their way (only real devices have them)."""
        drain = getattr(self.link, "drain", None)
        if drain:
            n = drain()
            if n:
                self.log(f"init: dropped {n} late repl{'y' if n == 1 else 'ies'}")

    def crcs(self, addr, count, block):
        out = []
        while count:
            n = min(count, 16)
            data = self.call(CRC, struct.pack("<III", addr, n * block, block))
            out += struct.unpack_from(f"<{n}H", data)
            addr, count = addr + n * block, count - n
        return out

    def erase(self, addr, size):
        step, kind = (0x100, 1) if size == 0x100 else (0x1000, 2)
        for a in range(addr, addr + size, step):
            self.call(ERASE, struct.pack("<II", a, kind))

    def write(self, addr, data):
        for o in range(0, len(data), CHUNK):
            part = data[o:o + CHUNK]
            self.call(WRITE, struct.pack("<II", addr + o, len(part)) + part)

    def leave(self):
        self.call(LEAVE, reply=False)

    @staticmethod
    def zone_problems(zone, size):
        bad = []
        if zone["addr"] != APP_ZONE:
            bad.append(f"zone starts at file {zone['addr']:#x}, expected {APP_ZONE:#x}")
        if zone["offset"] != ZONE_FLASH:
            bad.append(f"zone is at flash {zone['offset']:#x}, expected {ZONE_FLASH:#x}")
        if zone["align"] not in ALIGNS:
            bad.append(f"block size {zone['align']:#x}")
        elif zone["length"] < size - APP_ZONE:
            bad.append(f"zone length {zone['length']:#x} is shorter than the image")
        return bad

    def update(self, image, confirm=lambda plan: True, progress=lambda f: None):
        erased = False
        try:
            zone = self.init()
            self.log("update zone: " + ", ".join(f"{k} {v:#x}" for k, v in zone.items()))
            bad = self.zone_problems(zone, len(image))
            if bad:
                raise IOError("unexpected update zone (" + "; ".join(bad) + "), nothing erased")
            block, base = zone["align"], zone["offset"]
            data = bytearray(image[APP_ZONE:])
            n = -(-len(data) // block)
            data += b"\xff" * (n * block - len(data))
            want = [crc16(data[i * block:(i + 1) * block]) for i in range(n)]
            have = self.crcs(base, n, block)
            diff = [i for i in range(n) if want[i] != have[i]]
            self.log(f"{n} blocks of {block:#x}, {len(diff)} differ")
            if not diff:
                self.log("the controller already has this image; leaving the bootloader")
                self.leave()
                return True
            if not confirm(dict(zone, blocks=n, differ=len(diff))):
                raise IOError("cancelled, nothing erased")
            erased = True
            self.erase(base, block)                     # block 0 first: app header gone
            for i in range(1, n):
                if want[i] != have[i]:
                    self.erase(base + i * block, block)
                    self.write(base + i * block, data[i * block:(i + 1) * block])
                progress(i / n)
            self.write(base + CHUNK, data[CHUNK:block])  # block 0, header chunk last
            self.write(base, data[:CHUNK])
            if self.crcs(base, n, block) != want:
                raise IOError("verify failed: the controller stays in the bootloader, flash again")
            progress(1.0)
            self.log("update ok, restarting the controller")
            self.leave()
            return True
        except (IOError, struct.error) as e:
            if not erased:
                try:
                    self.leave()
                except Exception:
                    pass
            raise IOError(str(e)) from e


class Simulator:
    """Bootloader model for dry runs: flash indexed by file offset, zone at APP_ZONE."""

    def __init__(self, flash, zone=None, check=None):
        self.flash = bytearray(flash) + b"\xff" * 0x10000
        self.zone = zone or dict(addr=APP_ZONE, length=0xFFFFFFFF, offset=ZONE_FLASH, align=0x1000)
        self.check, self.count, self.left = check, {}, False

    def at(self, addr, size):
        if addr < self.zone["offset"]:
            raise AssertionError(f"address {addr:#x} below the zone")
        o = self.zone["addr"] + addr - self.zone["offset"]
        if o + size > len(self.flash):
            raise AssertionError(f"address {addr:#x} past the flash")
        return o

    def xfer(self, pkt, reply=True):
        assert len(pkt) == 64 and pkt[:2] == b"\xaa\x55"
        length = struct.unpack_from("<H", pkt, 2)[0]
        assert crc16(pkt[:4 + length]) == struct.unpack_from("<H", pkt, 4 + length)[0], "bad CRC"
        buf = bytearray(pkt)
        xor(buf, 4, length)
        cmd, data = buf[4], bytes(buf[6:4 + length])
        self.count[cmd] = self.count.get(cmd, 0) + 1
        out = b""
        if cmd == INIT:
            z = self.zone
            out = struct.pack("<4I", z["addr"], z["length"], z["offset"], z["align"])
        elif cmd == CRC:
            addr, size, block = struct.unpack("<III", data)
            o = self.at(addr, size)
            out = b"".join(struct.pack("<H", crc16(self.flash[a:a + block])) for a in range(o, o + size, block))
        elif cmd == ERASE:
            addr, kind = struct.unpack("<II", data)
            size = {1: 0x100, 2: 0x1000}[kind]
            o = self.at(addr, size)
            self.flash[o:o + size] = b"\xff" * size
        elif cmd == WRITE:
            addr, size = struct.unpack_from("<II", data)
            o = self.at(addr, size)
            assert all(b == 0xFF for b in self.flash[o:o + size]), f"write over unerased {addr:#x}"
            self.flash[o:o + size] = data[8:8 + size]
        elif cmd == LEAVE:
            self.left = True
            return None
        if self.check:
            self.check(self.flash)
        rep = bytearray(64)
        rep[0:4] = b"\xaa\x55" + struct.pack("<H", len(out) + 2)
        rep[4] = cmd
        rep[6:6 + len(out)] = out
        xor(rep, 4, len(out) + 2)
        return bytes(rep)


def power_cut_check(old, new):
    """After every packet: a valid app header must sit over the whole old or the whole new image."""
    states = dict(old=0, new=0, bootloader=0)
    heads = {old[APP_ZONE:APP_ZONE + 32], new[APP_ZONE:APP_ZONE + 32]} - {b"\xff" * 32}

    def check(flash):
        if bytes(flash[APP_ZONE:APP_ZONE + 32]) not in heads:
            states["bootloader"] += 1
        elif flash[APP_ZONE:len(new)] == old[APP_ZONE:]:
            states["old"] += 1
        elif flash[APP_ZONE:len(new)] == new[APP_ZONE:]:
            states["new"] += 1
        else:
            raise AssertionError("valid app header over a half-written app")
    return check, states


# --- USB access -------------------------------------------------------------------------------

class Device:
    """One HID interface: Linux hidraw node, or hidapi elsewhere."""

    def __init__(self, info):
        self.info = info
        if info["path"].startswith("/dev/hidraw"):
            self.fd = os.open(info["path"], os.O_RDWR)
            self.dev = None
        else:
            import hid
            self.dev = hid.device()
            self.dev.open_path(info["path"])

    def send(self, data):
        report = b"\x00" + data              # no report ID
        n = os.write(self.fd, report) if self.dev is None else self.dev.write(report)
        if n < 0:
            raise IOError("HID write failed")

    def receive(self, timeout=1.0):
        if self.dev is not None:
            r = self.dev.read(64, int(timeout * 1000))
            return bytes(r) if len(r) >= 64 else None
        if select.select([self.fd], [], [], timeout)[0]:
            r = os.read(self.fd, 64)
            return r if len(r) >= 64 else None
        return None

    def xfer(self, pkt, reply=True):
        self.send(pkt)
        return self.receive() if reply else None

    def drain(self, quiet=0.5):
        """Read and drop replies until none comes for `quiet` seconds; returns how many."""
        n = 0
        while n < 16 and self.receive(quiet) is not None:
            n += 1
        return n

    def close(self):
        os.close(self.fd) if self.dev is None else self.dev.close()


def usage_page(descriptor):
    """First Usage Page item of a HID report descriptor."""
    if descriptor[:1] == b"\x06" and len(descriptor) >= 3:
        return descriptor[1] | descriptor[2] << 8
    if descriptor[:1] == b"\x05" and len(descriptor) >= 2:
        return descriptor[1]
    return None


def interfaces():
    """G9 HID interfaces: dicts with pid, page, path, name."""
    found = []
    if sys.platform.startswith("linux"):
        for node in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
            try:
                uevent = open(f"{node}/device/uevent").read()
                desc = open(f"{node}/device/report_descriptor", "rb").read()
            except OSError:
                continue
            fields = dict(line.split("=", 1) for line in uevent.splitlines() if "=" in line)
            bus, vid, pid = (int(x, 16) for x in fields.get("HID_ID", "0:0:0").split(":"))
            if vid == VID:
                found.append(dict(pid=pid, page=usage_page(desc), name=fields.get("HID_NAME", ""),
                                  path="/dev/" + os.path.basename(node)))
    else:
        import hid
        for d in hid.enumerate(VID, 0):
            found.append(dict(pid=d["product_id"], page=d["usage_page"], name=d["product_string"],
                              path=d["path"].decode() if isinstance(d["path"], bytes) else d["path"]))
    return [d for d in found if any(d["pid"] in (m["app"], m["dfu"]) for m in MODELS.values())]


def model_of(pid):
    return next(k for k, m in MODELS.items() if pid in (m["app"], m["dfu"]))


def find(kind, page):
    hits = [d for d in interfaces() if d["page"] == page
            and d["pid"] == MODELS[model_of(d["pid"])][kind]]
    if len({d["path"] for d in hits}) > 1:
        sys.exit("more than one G9 found: connect only one (see probe)")
    return hits[0] if hits else None


def wait(kind, page, seconds):
    end = time.time() + seconds
    while time.time() < end:
        hit = find(kind, page)
        if hit:
            return hit
        time.sleep(0.5)
    return None


# --- commands ---------------------------------------------------------------------------------

def cmd_probe(_):
    found = interfaces()
    if not found:
        print("no G9 found")
    for d in found:
        model = model_of(d["pid"])
        mode = "bootloader" if d["pid"] == MODELS[model]["dfu"] else "running"
        page = f"{d['page']:#06x}" if d["page"] is not None else "?"
        print(f"G9 {model} {mode:10} {VID:04x}:{d['pid']:04x} usage page {page} {d['path']} {d['name']}")


def switch():
    d = find("app", PAGE_APP)
    if d is None:
        sys.exit("no running G9 with its vendor interface found (blue light mode? see probe)")
    dev = Device(d)
    try:
        dev.send(bytes([0x03, 0x01]) + bytes(62))
    finally:
        dev.close()
    print(f"G9 {model_of(d['pid'])}: sent the switch, waiting for the bootloader ...")
    hit = wait("dfu", PAGE_DFU, 20)
    if not hit:
        sys.exit("the bootloader did not show up within 20 s")
    print("bootloader ready")
    return hit


def cmd_switch(a):
    if not a.yes:
        sys.exit("add --yes: this restarts the controller into its bootloader")
    switch()


def cmd_flash(a):
    image, model = read_image(a.firmware)
    print(f"image: G9 {model}, ota.bin sha256 {sha256(image)}")
    d = switch() if a.switch else find("dfu", PAGE_DFU)
    if d is None:
        sys.exit("no G9 in its bootloader: run switch first, or add --switch")
    if model_of(d["pid"]) != model:
        sys.exit(f"the controller is a G9 {model_of(d['pid'])}, the image is for the G9 {model}: refusing")

    def confirm(plan):
        print(f"will rewrite {plan['differ']} of {plan['blocks']} blocks ({plan['align']:#x} bytes each)")
        return a.yes or input("type YES to flash: ").strip() == "YES"

    dev = Device(d)
    try:
        Bootloader(dev).update(image, confirm, lambda f: print(f"\r{f * 100:5.1f}%", end="", flush=True))
    except IOError as e:
        print()
        sys.exit(f"FAILED: {e}")
    finally:
        dev.close()
    print()
    if wait("app", PAGE_APP, 10):
        print("the controller is running again")
    else:
        print("the controller did not come back within 10 s: unplug it and plug it in again")


def cmd_reboot(_):
    d = find("dfu", PAGE_DFU)
    if d is None:
        sys.exit("no G9 in its bootloader")
    dev = Device(d)
    try:
        Bootloader(dev).leave()
    finally:
        dev.close()
    print("left the bootloader" + ("" if wait("app", PAGE_APP, 10) else "; not back yet: replug it"))


def simulate(old, new, zone=None):
    check, states = power_cut_check(old, new)
    sim = Simulator(old, zone, check)
    assert Bootloader(sim, log=lambda *x: None).update(new)
    assert bytes(sim.flash[:len(new)]) == new and sim.left
    return sim, states


def cmd_dryrun(a):
    image, model = read_image(a.firmware)
    if a.current:
        old, old_model = read_image(a.current)
        if old_model != model:
            sys.exit("the two images are for different models")
    else:
        old = image[:APP_ZONE] + b"\xff" * (len(image) - APP_ZONE)
    sim, states = simulate(old, image)
    names = {INIT: "init", CRC: "crc", ERASE: "erase", WRITE: "write", LEAVE: "leave"}
    print(f"G9 {model}: " + ", ".join(f"{names[k]} {v}" for k, v in sorted(sim.count.items())))
    print(f"a power cut after any packet leaves: old firmware {states['old']} times, bootloader "
          f"{states['bootloader']} times, new firmware {states['new']} times, never a broken app")


def cmd_selftest(_):
    assert crc16(b"123456789") == 0x31C3
    p = packet(LEAVE)
    assert p[:6] == b"\xaa\x55\x02\x00" + bytes([LEAVE ^ KEY[0], KEY[1]])
    rnd = random.Random(1)
    size = APP_ZONE + 0x9100
    new = bytes(rnd.randrange(256) for _ in range(size))
    cases = [new[:APP_ZONE] + b"\xff" * (size - APP_ZONE), new[:0x9000] + bytes(size - 0x9000),
             new[:0xB000] + bytes(0x1000) + new[0xC000:], new]
    for old in cases:
        simulate(old, new)
    simulate(cases[0], new, dict(addr=APP_ZONE, length=0xFFFFFFFF, offset=ZONE_FLASH, align=0x100))
    for zone in (dict(addr=0), dict(offset=0), dict(align=0x10000), dict(length=0x1000)):
        sim = Simulator(new, dict(dict(addr=APP_ZONE, length=0xFFFFFFFF, offset=ZONE_FLASH, align=0x1000), **zone))
        try:
            Bootloader(sim, log=lambda *x: None).update(cases[1])
            raise AssertionError(f"zone {zone} accepted")
        except IOError:
            pass
        assert ERASE not in sim.count and WRITE not in sim.count and sim.left
    sim = Simulator(new)
    try:
        Bootloader(sim, log=lambda *x: None).update(cases[1], confirm=lambda plan: False)
        raise AssertionError("cancel ignored")
    except IOError:
        pass
    assert ERASE not in sim.count and sim.left
    # the checker catches a writer that puts block 0 back before the rest
    check, _ = power_cut_check(cases[0], new)
    sim = Simulator(cases[0])
    bl = Bootloader(sim, log=lambda *x: None)
    bl.erase(ZONE_FLASH, 0x1000)
    sim.check = check
    try:
        bl.write(ZONE_FLASH, new[APP_ZONE:APP_ZONE + 0x1000])
        raise AssertionError("unsafe order not caught")
    except AssertionError as e:
        assert "half-written" in str(e)
    print("selftest OK")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("probe").set_defaults(fn=cmd_probe)
    p = sub.add_parser("switch")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(fn=cmd_switch)
    p = sub.add_parser("flash")
    p.add_argument("firmware", help="zip built by g9fw.py (or a stock zip), or an ota.bin")
    p.add_argument("--switch", action="store_true", help="restart a running controller into the bootloader first")
    p.add_argument("--yes", action="store_true", help="do not ask before erasing")
    p.set_defaults(fn=cmd_flash)
    sub.add_parser("reboot").set_defaults(fn=cmd_reboot)
    p = sub.add_parser("dryrun")
    p.add_argument("firmware")
    p.add_argument("--current", help="image the simulated controller holds (default: an erased app zone)")
    p.set_defaults(fn=cmd_dryrun)
    sub.add_parser("selftest").set_defaults(fn=cmd_selftest)
    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
