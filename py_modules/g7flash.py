#!/usr/bin/env python3
"""Flash the main MCU of a Legion G7 (3537:1129) from a computer, without the Legion app.

Only the main MCU (G6C_ISP.bin, AT32F403A, app at 0x0800B000). The left MCU (X3R.bin) and the PD
chip are never touched: our patch does not change them.

Protocol, as the Legion app 2.0.51 does it (com.xj.ota.set.legion.G7OTA, methods d0/G/n0):
  1. The running pad (vendor interface, usage page 0xFF00) gets `03 01`. The firmware sets mode 4,
     writes 0xAA at +0x10 of its saved config (flash 0x0801E000) and resets; the bootloader comes
     up as 05ac:063c.
  2. `8F` -> `8F <a> <b>` (the bootloader's version; the app asks it on every connection in DFU):
     we only erase once the bootloader has answered this read.
     `81` erase -> `81 00`.
  3. 58 bytes a packet: `80 <len> <offset LE32> <data>` -> `80 00`, then the same packet with `82`
     (the bootloader compares) -> `82 00`. Offsets are from the start of G6C_ISP.bin.
  4. `83` finish -> `83 00`; the pad restarts into the new firmware.
The bootloader is the USB device "Legion Gaming Controller G7 USB DFU"; like the app
(GameSirG7Management.b, UsbOTGService.g/m) we use interface 0, which must have exactly two
interrupt endpoints, through usbdevfs. Packets go out as is (no padding), replies are read as
64 bytes with a 2 s timeout. The Galileo G8 uses the same 05ac:063c: the name tells them apart.

Safety:
  - the running pad must report left chip 2.1 (`20 9F`), the version both known images ship with;
    a pad with an older left chip is updated with the Legion app first (the app forces it anyway
    below 130.0-2.0: DeviceManager.d)
  - only images whose sha256 is known (official 130.9, our patched 130.50), unless --unknown-ok;
    any image must look like a main-MCU app (stack in RAM, reset vector inside the image) and end
    before the config page at 0x0801E000, which the protocol must never reach
  - nothing is erased before the bootloader answers and you confirm
  - every packet is read back by the bootloader (82) before the next one
  - the DFU flag is cleared only by the app firmware at boot (FUN_0800f8f0), so a pad stopped
    halfway should come back in its bootloader and `flash` can be run again; the official app
    also resumes a pad already in its bootloader (G7OTA.d0). The bootloader code is in no file.
  - the app asks for a stick calibration after every update: the bootloader probably erases the
    config pages too. Calibration (and dead zones) are then redone on the pad, see CALIBRATION.

  python3 g7flash.py probe                        G7 interfaces and firmware version (writes nothing)
  python3 g7flash.py switch --yes                 restart the pad into its bootloader
  python3 g7flash.py flash IMAGE [--switch]       IMAGE: G6C_ISP.bin or a legion-g7 zip
  python3 g7flash.py dryrun IMAGE                 simulate a flash, power cuts and errors included
  python3 g7flash.py selftest

Linux only, needs root.
"""
import argparse
import ctypes
import fcntl
import glob
import hashlib
import os
import select
import struct
import sys
import time
import zipfile

VID, PID = 0x3537, 0x1129
BOOT_VID, BOOT_PID = 0x05AC, 0x063C
PAGE_APP = 0xFF00
BASE = 0x0800B000
CONFIG = 0x0801E000
MAX_SIZE = CONFIG - BASE
KNOWN = {
    "3e3e3093d24419e64a11576db0559441f5cfe5d6774ea8a1e9d67e4133ae45b3": "official 130.9",
    "109ba65f16783193a91726409aa618bf3c88854d82f07c3af989c6e3c46ac312": "patched 130.50",
}
HELLO, ERASE, WRITE, VERIFY, FINISH = 0x8F, 0x81, 0x80, 0x82, 0x83
LEFT_OK = "2.1"   # left chip version paired with the main images in KNOWN (zip 130.09-2.1)
CHUNK = 58
TRIES = 3
BOOT_NAME = "legion gaming controller g7 usb dfu"
CALIBRATION = """If the sticks or triggers are off, calibrate on the pad (firmware FUN_0800f4a0, FUN_0800f578):
  1. hold Start + Select + Home for about 2 s, until the LEDs change;
  2. leave sticks and triggers at rest and press A (centres);
  3. turn both sticks round the edge a few times and pull both triggers fully;
  4. press A (saved). This also puts the dead zones back to 5/100 and the triggers to 5-95."""


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def read_image(path, unknown_ok=False):
    """G6C_ISP.bin, or a zip holding it -> bytes. Refuses anything that is not a main-MCU image."""
    if zipfile.is_zipfile(path):
        data = zipfile.ZipFile(path).read("G6C_ISP.bin")
    else:
        data = open(path, "rb").read()
    problems = image_problems(data)
    if problems:
        sys.exit(f"{path}: " + "; ".join(problems))
    if sha256(data) not in KNOWN and not unknown_ok:
        sys.exit(f"{path}: unknown image (sha256 {sha256(data)}); add --unknown-ok to flash it anyway")
    return data


def image_problems(data):
    bad = []
    if not 0x400 <= len(data) <= MAX_SIZE:
        bad.append(f"size {len(data)} outside 1 KiB..{MAX_SIZE} (it would reach the config page)")
    if len(data) >= 8:
        sp, reset = struct.unpack_from("<II", data)
        if not 0x20000000 < sp <= 0x20018000:
            bad.append(f"initial stack {sp:#x} not in RAM")
        if not (reset & 1 and BASE <= reset - 1 < BASE + len(data)):
            bad.append(f"reset vector {reset:#x} not inside the image at {BASE:#x}")
    return bad


class Bootloader:
    """Host side of the protocol over a link with xfer(packet) -> reply bytes or None."""

    def __init__(self, link, log=print):
        self.link, self.log = link, log

    def call(self, pkt):
        for attempt in range(TRIES):
            raw = self.link.xfer(bytes(pkt))
            if raw and len(raw) >= 2 and raw[0] == pkt[0] and raw[1] == 0:
                return
            self.log(f"command {pkt[0]:#x}: reply {raw[:4].hex() if raw else None}, "
                     f"{'retrying' if attempt < TRIES - 1 else 'giving up'}")
            time.sleep(0.1)
        raise IOError(f"command {pkt[0]:#x} at offset {struct.unpack_from('<I', pkt, 2)[0] if len(pkt) > 6 else 0:#x} failed")

    def hello(self):
        """Read only: the bootloader's version, proof that both directions work."""
        for _ in range(TRIES):
            raw = self.link.xfer(bytes([HELLO]))
            if raw and len(raw) >= 3 and raw[0] == HELLO:
                return f"{raw[1]}.{raw[2]}"
            time.sleep(0.1)
        raise IOError("the bootloader does not answer 8F: nothing erased")

    def update(self, image, confirm=lambda: True, progress=lambda f: None):
        self.log(f"bootloader version {self.hello()}")
        if not confirm():
            raise IOError("cancelled, nothing erased")
        self.call(bytes([ERASE]))
        for off in range(0, len(image), CHUNK):
            part = image[off:off + CHUNK]
            pkt = bytearray([WRITE, len(part)]) + struct.pack("<I", off) + part
            self.call(pkt)
            pkt[0] = VERIFY
            self.call(pkt)
            progress(min(off + CHUNK, len(image)) / len(image))
        self.call(bytes([FINISH]))


class Simulator:
    """Bootloader model: erase clears the app area, writes need erased flash, verify compares,
    finish clears the DFU flag. `fail` maps a packet number to a bad reply (error injection)."""

    def __init__(self, old, check=None, fail=()):
        self.flash = bytearray(old) + b"\xff" * (MAX_SIZE - len(old))
        self.dfu, self.check, self.fail, self.n, self.count = True, check, set(fail), 0, {}

    def xfer(self, pkt):
        self.n += 1
        cmd = pkt[0]
        self.count[cmd] = self.count.get(cmd, 0) + 1
        if self.n in self.fail:
            return bytes([cmd, 1]) + bytes(62)
        status = 0
        if cmd == HELLO:
            return bytes([HELLO, 1, 0]) + bytes(61)
        if cmd == ERASE:
            self.flash[:] = b"\xff" * MAX_SIZE
        elif cmd in (WRITE, VERIFY):
            size, off = pkt[1], struct.unpack_from("<I", pkt, 2)[0]
            data = pkt[6:6 + size]
            assert len(data) == size and off + size <= MAX_SIZE, f"bad packet at {off:#x}"
            if cmd == WRITE:
                if self.flash[off:off + size] == data:
                    pass  # a retried write of the same bytes
                else:
                    assert all(b == 0xFF for b in self.flash[off:off + size]), f"write over unerased {off:#x}"
                    self.flash[off:off + size] = data
            else:
                status = 0 if self.flash[off:off + size] == data else 1
        elif cmd == FINISH:
            self.dfu = False
        else:
            raise AssertionError(f"unknown command {cmd:#x}")
        if self.check:
            self.check(self)
        return bytes([cmd, status]) + bytes(62)


def power_cut_check(new):
    """After every packet: either the DFU flag is still set (the pad restarts into its bootloader)
    or the whole new image is in flash."""
    states = dict(bootloader=0, new=0)

    def check(sim):
        if sim.dfu:
            states["bootloader"] += 1
        elif sim.flash[:len(new)] == new:
            states["new"] += 1
        else:
            raise AssertionError("DFU flag cleared over an incomplete image")
    return check, states


# --- USB access (Linux) -----------------------------------------------------------------------

def _read(path, mode="r"):
    try:
        with open(path, mode) as f:
            return f.read()
    except OSError:
        return None


def hidraw_nodes(vid, pid):
    """hidraw nodes of a USB device: dicts with path, page, numbered (report IDs in use)."""
    out = []
    for node in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
        uevent, desc = _read(f"{node}/device/uevent"), _read(f"{node}/device/report_descriptor", "rb")
        if not uevent or desc is None:
            continue
        fields = dict(line.split("=", 1) for line in uevent.splitlines() if "=" in line)
        _, v, p = (int(x, 16) for x in fields.get("HID_ID", "0:0:0").split(":"))
        if (v, p) == (vid, pid):
            out.append(dict(path="/dev/" + os.path.basename(node), page=usage_page(desc),
                            numbered=b"\x85" in hid_items(desc)))
    return out


def usage_page(desc):
    if desc[:1] == b"\x06" and len(desc) >= 3:
        return desc[1] | desc[2] << 8
    if desc[:1] == b"\x05" and len(desc) >= 2:
        return desc[1]
    return None


def hid_items(desc):
    """Prefix bytes of the short items of a report descriptor (to find Report ID, 0x85)."""
    tags, i = bytearray(), 0
    while i < len(desc):
        b = desc[i]
        if b == 0xFE:  # long item
            i += 3 + (desc[i + 1] if i + 1 < len(desc) else 0)
            continue
        tags.append(b)
        i += 1 + (0, 1, 2, 4)[b & 3]
    return bytes(tags)


def usb_devices(vid, pid):
    return [d for d in glob.glob("/sys/bus/usb/devices/*")
            if _read(f"{d}/idVendor") and int(_read(f"{d}/idVendor"), 16) == vid
            and int(_read(f"{d}/idProduct"), 16) == pid]


class Hidraw:
    def __init__(self, node):
        self.fd = os.open(node["path"], os.O_RDWR)
        self.prefix = b"" if node["numbered"] else b"\x00"
        self.drain()

    def send(self, data):
        if os.write(self.fd, self.prefix + bytes(data)) < 0:
            raise IOError("HID write failed")

    def receive(self, timeout=2.0):
        if select.select([self.fd], [], [], timeout)[0]:
            return os.read(self.fd, 64)
        return None

    def drain(self):
        while self.receive(0.05) is not None:
            pass

    def xfer(self, pkt):
        self.send(pkt)
        return self.receive()

    def close(self):
        os.close(self.fd)


def _ioc(direction, nr, size):
    return direction << 30 | size << 16 | ord("U") << 8 | nr


PTR = ctypes.sizeof(ctypes.c_void_p)
BULK_STRUCT = "IIIxxxxQ" if PTR == 8 else "IIIL"
IOCTL_STRUCT = "iiQ" if PTR == 8 else "iiL"
USBDEVFS_BULK = _ioc(3, 2, struct.calcsize(BULK_STRUCT))
USBDEVFS_CLAIM = _ioc(2, 15, 4)
USBDEVFS_RELEASE = _ioc(2, 16, 4)
USBDEVFS_IOCTL = _ioc(3, 18, struct.calcsize(IOCTL_STRUCT))
USBDEVFS_DISCONNECT = _ioc(0, 22, 0)
LIBC = ctypes.CDLL(None, use_errno=True)


class Usbdevfs:
    """Raw transfers through /dev/bus/usb, as the app does: interface 0 with exactly two interrupt
    endpoints, one in and one out. Detaches the kernel driver of that interface."""

    @staticmethod
    def check(sysdev):
        eps = endpoints(sysdev, 0)
        if len(eps) != 2 or {e["type"] for e in eps} != {"Interrupt"} or {e["dir"] for e in eps} != {"in", "out"}:
            raise IOError(f"interface 0 of the bootloader is not as the app expects: {eps}")
        return (next(e["addr"] for e in eps if e["dir"] == d) for d in ("in", "out"))

    def __init__(self, sysdev):
        self.ifno = 0
        self.ep_in, self.ep_out = Usbdevfs.check(sysdev)
        bus, dev = (int(_read(f"{sysdev}/{k}")) for k in ("busnum", "devnum"))
        self.fd = os.open(f"/dev/bus/usb/{bus:03d}/{dev:03d}", os.O_RDWR)
        try:
            fcntl.ioctl(self.fd, USBDEVFS_IOCTL, struct.pack(IOCTL_STRUCT, self.ifno, USBDEVFS_DISCONNECT, 0))
        except OSError:
            pass  # no driver bound
        fcntl.ioctl(self.fd, USBDEVFS_CLAIM, struct.pack("I", self.ifno))

    def _bulk(self, ep, buf, timeout_ms):
        cbuf = ctypes.create_string_buffer(bytes(buf), len(buf))
        arg = struct.pack(BULK_STRUCT, ep, len(buf), timeout_ms, ctypes.addressof(cbuf))
        a = ctypes.create_string_buffer(arg, len(arg))
        n = LIBC.ioctl(self.fd, ctypes.c_ulong(USBDEVFS_BULK), a)   # returns the bytes moved
        if n < 0:
            raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()))
        return cbuf.raw[:n]

    def xfer(self, pkt):
        self._bulk(self.ep_out, pkt, 500)
        try:
            return self._bulk(self.ep_in, bytes(64), 2000)
        except OSError:
            return None

    def close(self):
        try:
            fcntl.ioctl(self.fd, USBDEVFS_RELEASE, struct.pack("I", self.ifno))
        finally:
            os.close(self.fd)


def endpoints(sysdev, ifno):
    out = []
    for intf in glob.glob(f"{sysdev}/*:*"):
        if int(_read(f"{intf}/bInterfaceNumber") or "-1", 16) != ifno:
            continue
        for ep in sorted(glob.glob(f"{intf}/ep_*")):
            out.append(dict(addr=int(_read(f"{ep}/bEndpointAddress"), 16), type=(_read(f"{ep}/type") or "").strip(),
                            dir=(_read(f"{ep}/direction") or "").strip(),
                            size=int(_read(f"{ep}/wMaxPacketSize") or "0", 16)))
    return out


def product(sysdev):
    return (_read(f"{sysdev}/product") or "").strip()


def open_bootloader():
    devs = usb_devices(BOOT_VID, BOOT_PID)
    if len(devs) > 1:
        sys.exit("more than one device 05ac:063c: connect only the G7")
    if not devs:
        return None
    if product(devs[0]).lower() != BOOT_NAME:
        sys.exit(f"05ac:063c is {product(devs[0])!r}, not the G7 bootloader: nothing done")
    return Usbdevfs(devs[0])


def wait_for(vid, pid, seconds):
    end = time.time() + seconds
    while time.time() < end:
        if usb_devices(vid, pid):
            return True
        time.sleep(0.5)
    return False


# --- commands ---------------------------------------------------------------------------------

def _ask(dev, request, accept):
    for _ in range(TRIES):
        dev.drain()
        dev.send(request)
        end = time.time() + 2
        while time.time() < end:
            p = dev.receive(max(0.0, end - time.time()))
            if p and accept(p):
                return p
    return None


def pad_versions():
    """Versions of the three chips, with the read requests the app sends on every connection:
    `01 01` main, `20 9F` left (`20 9F a b`), `A0 9F` PD (byte 7). None if no single pad."""
    nodes = [n for n in hidraw_nodes(VID, PID) if n["page"] == PAGE_APP]
    if len(nodes) != 1:
        return None
    dev = Hidraw(nodes[0])
    try:
        main = _ask(dev, b"\x01\x01", lambda p: len(p) >= 20 and p[0] == 0xC9)
        left = _ask(dev, b"\x20\x9f", lambda p: len(p) >= 4 and p[:2] == b"\x20\x9f")
        pd = _ask(dev, b"\xa0\x9f", lambda p: len(p) >= 8 and p[:2] == b"\xa0\x9f")
    finally:
        dev.close()
    return dict(main=f"{main[12]}.{main[11]:02d}" if main else None,
                left=f"{left[2]}.{left[3]}" if left else None,
                pd=str(pd[7]) if pd else None,
                raw=main.hex(" ") if main else None)


def versions_line(v):
    return f"main {v['main'] or '?'}, left {v['left'] or '?'}, PD {v['pd'] or '?'}" if v else "no reply"


def firmware_version():
    v = pad_versions()
    return (v["main"], v["raw"]) if v and v["main"] else None


def cmd_probe(_):
    found = False
    for vid, pid, what in ((VID, PID, "running"), (BOOT_VID, BOOT_PID, "bootloader")):
        for d in usb_devices(vid, pid):
            found = True
            print(f"{what} {vid:04x}:{pid:04x} {os.path.basename(d)} {product(d)!r}")
            for intf in sorted(glob.glob(f"{d}/*:*")):
                ifno = int(_read(f"{intf}/bInterfaceNumber"), 16)
                cls = (_read(f"{intf}/bInterfaceClass") or "?").strip()
                drv = os.path.basename(os.path.realpath(f"{intf}/driver")) if os.path.exists(f"{intf}/driver") else "-"
                eps = ", ".join(f"{e['addr']:#04x} {e['type']} {e['dir']} {e['size']}" for e in endpoints(d, ifno))
                print(f"   interface {ifno} class {cls} driver {drv}: {eps}")
            for n in hidraw_nodes(vid, pid):
                page = f"{n['page']:#06x}" if n["page"] is not None else "?"
                print(f"   {n['path']} usage page {page}{' (report IDs)' if n['numbered'] else ''}")
            if what == "running":
                v = pad_versions()
                print(f"   firmware: {versions_line(v)}" + (f"  (01 01: {v['raw']})" if v and v["raw"] else ""))
            elif product(d).lower() != BOOT_NAME:
                print("   not the G7 bootloader")
            else:
                try:
                    Usbdevfs.check(d)
                    print("   interface 0 as the app expects: flash can talk to it")
                except IOError as e:
                    print(f"   {e}")
    if not found:
        print("no G7 found")


def switch():
    if usb_devices(BOOT_VID, BOOT_PID):
        return
    nodes = [n for n in hidraw_nodes(VID, PID) if n["page"] == PAGE_APP]
    if len(usb_devices(VID, PID)) != 1 or len(nodes) != 1:
        sys.exit("need exactly one running G7 with its vendor interface (usage page 0xFF00): see probe")
    dev = Hidraw(nodes[0])
    try:
        dev.send(b"\x03\x01")
        try:
            busy = dev.receive(0.5)
        except OSError:
            busy = None  # the pad already went away to restart
    finally:
        dev.close()
    if busy and busy[:4] == b"\x03\x01\x01\x00":
        sys.exit("the pad answered busy (03 01 01 00: a left chip update is running): nothing done")
    print("sent the switch, waiting for the bootloader ...")
    if not wait_for(BOOT_VID, BOOT_PID, 20):
        sys.exit("the bootloader (05ac:063c) did not show up within 20 s")
    time.sleep(1.0)  # the app waits too before talking to it


def cmd_switch(a):
    if not a.yes:
        sys.exit("add --yes: this restarts the pad into its bootloader")
    switch()
    print("bootloader ready")


def cmd_flash(a):
    image = read_image(a.image, a.unknown_ok)
    print(f"image: {KNOWN.get(sha256(image), 'unknown')}, {len(image)} bytes, sha256 {sha256(image)}")
    if usb_devices(VID, PID):
        v = pad_versions()
        print(f"pad now: {versions_line(v)}")
        if not v or v["left"] != LEFT_OK:
            sys.exit(f"the left chip must be {LEFT_OK} (it is {v['left'] if v else 'unknown'}): update the pad with "
                     "the Legion app first. Nothing done.")
    if a.switch:
        switch()
    try:
        dev = open_bootloader()
    except IOError as e:
        sys.exit(f"{e}\nNothing erased. The pad stays in its bootloader: the Legion app can update it from there.")
    if dev is None:
        sys.exit("no G7 in its bootloader: run switch first, or add --switch")
    boot = usb_devices(BOOT_VID, BOOT_PID)[0]
    print("bootloader: " + ", ".join(f"{e['addr']:#04x} {e['type']} {e['dir']} {e['size']}" for e in endpoints(boot, 0)))

    def confirm():
        print(f"will erase the main MCU app and write {len(image)} bytes")
        return a.yes or input("type YES to flash: ").strip() == "YES"

    try:
        Bootloader(dev).update(image, confirm, lambda f: print(f"\r{f * 100:5.1f}%", end="", flush=True))
    except IOError as e:
        print()
        sys.exit(f"FAILED: {e}\nThe pad should stay in its bootloader: run flash again.")
    finally:
        dev.close()
    print()
    if wait_for(VID, PID, 10):
        time.sleep(1.0)
        v = firmware_version()
        print(f"the pad is running again, firmware {v[0] if v else 'unknown'}")
    else:
        print("the pad did not come back within 10 s: unplug it and plug it in again")
    print(CALIBRATION)


def simulate(old, new, fail=()):
    check, states = power_cut_check(new)
    sim = Simulator(old, check, fail)
    Bootloader(sim, log=lambda *x: None).update(new)
    assert bytes(sim.flash[:len(new)]) == new and not sim.dfu
    return sim, states


def cmd_dryrun(a):
    image = read_image(a.image, a.unknown_ok)
    sim, states = simulate(b"", image, fail={5, 6})
    names = {HELLO: "hello", ERASE: "erase", WRITE: "write", VERIFY: "verify", FINISH: "finish"}
    print(", ".join(f"{names[k]} {v}" for k, v in sorted(sim.count.items())) + " (two injected errors)")
    print(f"a power cut after any packet leaves: bootloader {states['bootloader']} times, "
          f"new firmware {states['new']} times, never a broken app")


def cmd_selftest(_):
    import random
    rnd = random.Random(7)
    new = struct.pack("<II", 0x200064A0, BASE + 0x291) + bytes(rnd.randrange(256) for _ in range(68100))
    old = struct.pack("<II", 0x200064A0, BASE + 0x291) + bytes(rnd.randrange(256) for _ in range(68000))
    assert not image_problems(new)
    assert image_problems(new + bytes(MAX_SIZE))  # would reach the config page
    assert image_problems(b"\0" * 0x1000)
    simulate(old, new)
    simulate(old, new, fail={1, 2, 40, 41})  # retries
    sim = Simulator(old)
    try:
        Bootloader(sim, log=lambda *x: None).update(new, confirm=lambda: False)
        raise AssertionError("cancel ignored")
    except IOError:
        pass
    assert ERASE not in sim.count
    sim = Simulator(old, fail={50, 51, 52})
    try:
        Bootloader(sim, log=lambda *x: None).update(new)
        raise AssertionError("failure ignored")
    except IOError:
        pass
    assert sim.dfu and FINISH not in sim.count  # stopped in the bootloader, flash again
    simulate(bytes(sim.flash), new)
    print("selftest OK")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("probe").set_defaults(fn=cmd_probe)
    p = sub.add_parser("switch")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(fn=cmd_switch)
    for name, fn in (("flash", cmd_flash), ("dryrun", cmd_dryrun)):
        p = sub.add_parser(name)
        p.add_argument("image", help="G6C_ISP.bin or a legion-g7 zip")
        p.add_argument("--unknown-ok", action="store_true", help="accept an image whose hash is not known")
        if name == "flash":
            p.add_argument("--switch", action="store_true", help="restart a running pad into the bootloader first")
            p.add_argument("--yes", action="store_true", help="do not ask before erasing")
        p.set_defaults(fn=fn)
    sub.add_parser("selftest").set_defaults(fn=cmd_selftest)
    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
