"""Settings of the Lenovo Legion G9 controller over its configuration channel (GCM).

The G9 takes configuration commands on its vendor HID interface (usage page 0xFF7A). On Linux that
interface is a hidraw node; frames are written as output reports without a report ID, so every write
starts with a 0 byte that the kernel strips.

Protocol facts from the G9 Control documentation by JRobertoMA
(https://github.com/JRobertoMA/g9-control-center, docs/02-gcm-protocol.md and docs/03-settings.md).
This module is an independent implementation.

Usable on its own for testing (needs write access to the hidraw node, so usually root):
    sudo python3 g9gcm.py dump
    sudo python3 g9gcm.py set vibration 2
"""

import json
import os
import select
import sys
import threading
import time

VENDOR_ID = "3537"
GCM_DESCRIPTOR_PREFIX = b"\x06\x7a\xff"  # Usage Page (Vendor 0xFF7A)
TIMEOUT = 0.4
RETRIES = 3

# Dead zones (command 07): zone -> (key, factory value)
DEADZONES = {
    1: ("left_stick_inner", 10),
    2: ("right_stick_inner", 10),
    3: ("left_stick_outer", 100),
    4: ("right_stick_outer", 100),
    5: ("left_trigger_start", 5),
    6: ("right_trigger_start", 5),
    7: ("left_trigger_end", 95),
    8: ("right_trigger_end", 95),
}
DEADZONE_BY_KEY = {key: zone for zone, (key, _) in DEADZONES.items()}
# Pairs that must stay ordered: (lower, upper)
DEADZONE_PAIRS = [(1, 3), (2, 4), (5, 7), (6, 8)]

DPAD_FUNCTIONS = {1: "dpad_diagonal_lock", 4: "left_stick_dpad_swap"}
DPAD_BY_KEY = {key: fn for fn, key in DPAD_FUNCTIONS.items()}

VIBRATION_LEVELS = [0, 25, 50, 75, 100]
LAYOUT_STANDARD = 0x10
LAYOUT_SWAPPED = 0x04

FACTORY = {
    **{key: value for key, value in DEADZONES.values()},
    "quick_trigger_left": False,
    "quick_trigger_right": False,
    "dpad_diagonal_lock": False,
    "left_stick_dpad_swap": False,
    "vibration": 3,
    "layout_swapped": False,
}


class G9Error(Exception):
    pass


def sum8(data):
    return sum(data) & 0xFF


def frame(*body):
    """Standard frame: cmd sub len action data... sum8, where len counts the whole frame."""
    body = list(body)
    body.insert(2, len(body) + 2)
    return bytes(body + [sum8(body)])


def find_hidraw(root="/"):
    base = os.path.join(root, "sys/class/hidraw")
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return None
    for name in names:
        device = os.path.join(base, name, "device")
        try:
            with open(os.path.join(device, "report_descriptor"), "rb") as f:
                descriptor = f.read(3)
            with open(os.path.join(device, "uevent")) as f:
                uevent = f.read().upper()
        except OSError:
            continue
        if descriptor == GCM_DESCRIPTOR_PREFIX and VENDOR_ID in uevent:
            return "/dev/" + name
    return None


class G9:
    """One open GCM channel. Every request waits for its own reply; other packets are skipped."""

    def __init__(self, path=None):
        self.path = path or find_hidraw()
        if not self.path:
            raise G9Error("no Legion G9 configuration interface found (is the pad in Android mode?)")
        self.fd = os.open(self.path, os.O_RDWR | os.O_NONBLOCK)
        self.lock = threading.Lock()

    def close(self):
        os.close(self.fd)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _drain(self):
        while select.select([self.fd], [], [], 0)[0]:
            try:
                os.read(self.fd, 64)
            except BlockingIOError:
                break

    def request(self, data, accept):
        """Send data, return the first packet for which accept(packet) is true."""
        with self.lock:
            for _ in range(RETRIES):
                self._drain()
                os.write(self.fd, b"\x00" + bytes(data))
                deadline = time.monotonic() + TIMEOUT
                while (left := deadline - time.monotonic()) > 0:
                    if not select.select([self.fd], [], [], left)[0]:
                        break
                    try:
                        packet = os.read(self.fd, 64)
                    except BlockingIOError:
                        continue
                    if accept(packet):
                        return packet
        raise G9Error(f"no reply to {bytes(data).hex(' ')}")

    @staticmethod
    def _standard(cmd, sub):
        def accept(p):
            if len(p) < 4 or p[0] != cmd or p[1] != sub:
                return False
            n = p[2]
            return 4 <= n <= len(p) and p[n - 1] == sum8(p[: n - 1])
        return accept

    # ---- information ----

    def info(self):
        p = self.request([0x01, 0x01], lambda p: len(p) >= 20 and p[0] == 0xC9)
        return {
            "hardware": f"{p[8]}.{p[7]}",
            "firmware": f"{p[12]}.{p[11]:02d}",
            "gcm": f"{p[18]}.{p[17]}",
        }

    # ---- dead zones (07) ----

    def get_deadzone(self, zone):
        p = self.request(frame(0x07, zone, 0x00, 0x00), self._standard(0x07, zone))
        return p[4]

    def set_deadzone(self, zone, value):
        lo, hi = (0, 99) if zone in (1, 2, 5, 6) else (1, 100)
        if not lo <= value <= hi:
            raise G9Error(f"dead zone {zone}: {value} outside {lo}-{hi}")
        self.request(frame(0x07, zone, 0x01, value), self._standard(0x07, zone))
        if (got := self.get_deadzone(zone)) != value:
            raise G9Error(f"dead zone {zone}: wrote {value}, read back {got}")

    # ---- quick trigger (21): 01 on, 02 off ----

    def get_quick_trigger(self):
        accept = lambda p: len(p) >= 5 and p[0] == 0x21 and p[1] == 0x00 and p[4] == sum8(p[:4])
        p = self.request([0x21, 0x00, 0x01, 0x01, 0x23], accept)
        return p[2] == 0x01, p[3] == 0x01

    def set_quick_trigger(self, left, right):
        body = [0x21, 0x01, 0x01 if left else 0x02, 0x01 if right else 0x02]
        body.append(sum8(body))
        self.request(body, lambda p: len(p) >= 5 and p[0] == 0x21 and p[1] == 0x01)
        if (got := self.get_quick_trigger()) != (bool(left), bool(right)):
            raise G9Error(f"quick trigger: wrote {(left, right)}, read back {got}")

    # ---- d-pad functions (23) ----

    def get_dpad(self, fn):
        p = self.request(frame(0x23, fn, 0x00, 0x00), self._standard(0x23, fn))
        return p[4] == 1

    def set_dpad(self, fn, on):
        self.request(frame(0x23, fn, 0x01, 1 if on else 0), self._standard(0x23, fn))
        if (got := self.get_dpad(fn)) != bool(on):
            raise G9Error(f"d-pad function {fn}: wrote {on}, read back {got}")

    # ---- vibration (25 01): bytes 4 and 8 are the grips, 5-7 / 9-11 trigger motors (unused) ----

    def get_vibration_raw(self):
        p = self.request(frame(0x25, 0x01, 0x00, *[0] * 8), self._standard(0x25, 0x01))
        return list(p[4:12])

    def get_vibration(self):
        raw = self.get_vibration_raw()
        return raw[0], raw[4]

    def set_vibration(self, left, right):
        raw = self.get_vibration_raw()
        raw[0], raw[4] = left, right
        self.request(frame(0x25, 0x01, 0x01, *raw), self._standard(0x25, 0x01))
        if (got := self.get_vibration()) != (left, right):
            raise G9Error(f"vibration: wrote {(left, right)}, read back {got}")

    # ---- button layout (1E) ----

    def get_layout(self):
        p = self.request([0x1E, 0x00, 0x1E], lambda p: len(p) >= 3 and p[0] == 0x1E and p[2] == sum8(p[:2]))
        return p[1]

    def set_layout(self, swapped):
        value = LAYOUT_SWAPPED if swapped else LAYOUT_STANDARD
        self.request([0x1E, value, sum8([0x1E, value])], lambda p: len(p) >= 3 and p[0] == 0x1E)
        if (got := self.get_layout()) != value:
            raise G9Error(f"layout: wrote {value:#x}, read back {got:#x}")

    # ---- everything at once ----

    def state(self):
        s = {"connected": True, "device": self.path, **self.info()}
        for zone, (key, _) in DEADZONES.items():
            s[key] = self.get_deadzone(zone)
        s["quick_trigger_left"], s["quick_trigger_right"] = self.get_quick_trigger()
        for fn, key in DPAD_FUNCTIONS.items():
            s[key] = self.get_dpad(fn)
        left, right = self.get_vibration()
        s["vibration_left"], s["vibration_right"] = left, right
        s["vibration"] = min(range(5), key=lambda i: abs(VIBRATION_LEVELS[i] - max(left, right)))
        s["layout_swapped"] = self.get_layout() == LAYOUT_SWAPPED
        return s

    def apply(self, key, value):
        """Write one setting by the key state() uses."""
        if key in DEADZONE_BY_KEY:
            self.set_deadzone(DEADZONE_BY_KEY[key], int(value))
        elif key in ("quick_trigger_left", "quick_trigger_right"):
            left, right = self.get_quick_trigger()
            if key == "quick_trigger_left":
                left = bool(value)
            else:
                right = bool(value)
            self.set_quick_trigger(left, right)
        elif key in DPAD_BY_KEY:
            self.set_dpad(DPAD_BY_KEY[key], bool(value))
        elif key == "vibration":
            level = VIBRATION_LEVELS[int(value)]
            self.set_vibration(level, level)
        elif key == "layout_swapped":
            self.set_layout(bool(value))
        else:
            raise G9Error(f"unknown setting {key}")

    def factory_defaults(self):
        """Rewrite each setting with its factory value, as the official app does. Lights are left alone."""
        for key, value in FACTORY.items():
            self.apply(key, value)


def main(argv):
    if len(argv) >= 1 and argv[0] == "dump":
        with G9() as g9:
            print(json.dumps(g9.state(), indent=2))
    elif len(argv) == 3 and argv[0] == "set":
        value = {"on": 1, "off": 0, "true": 1, "false": 0}.get(argv[2].lower(), argv[2])
        with G9() as g9:
            g9.apply(argv[1], int(value))
            print(json.dumps(g9.state(), indent=2))
    else:
        print(__doc__)
        print("settings:", ", ".join(FACTORY))
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
