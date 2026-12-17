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

# Models by USB product id. The G7 is a subset of the G9 in the Legion app (LegionG7DevCfg): no
# vibration level (25), macros (53) or lights (05), two paddles, and a firmware of its own. Its
# vendor interface is on usage page 0xFF00 (seen on a G7 3537:1129); the app picks the interface by
# its endpoints, not by the page.
G9_FEATURES = ("vibration", "macros", "lights", "firmware", "button_swap")
MODELS = {
    0x1134: dict(name="Legion G9", paddles=(1, 2, 3, 4), features=G9_FEATURES, page=GCM_DESCRIPTOR_PREFIX),
    0x1136: dict(name="Legion G9 (2026)", paddles=(1, 2, 3, 4), features=G9_FEATURES, page=GCM_DESCRIPTOR_PREFIX),
    0x1129: dict(name="Legion G7", paddles=(1, 2), features=("firmware", "calibration"), page=b"\x06\x00\xff",
                 factory={"left_stick_inner": 5, "right_stick_inner": 5}),
}
# Any other pad (other GameSir models share the vendor id and the GCM channel) is left alone: it is
# only reported as unsupported. A pad opened by an explicit path (probes) gets no features.
UNKNOWN_MODEL = dict(name="unsupported controller", paddles=(1, 2), features=(), page=None)


def model_of(pid):
    return MODELS.get(pid, UNKNOWN_MODEL)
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

# Back paddles (command 1F / 53): index -> name
PADDLES = {1: "L4", 2: "R4", 3: "L5", 4: "R5"}
MACRO = 0xFF
MACRO_MAX_EVENTS = 12  # the Legion app's macroMaxRecordEventCount for the G9
MACRO_PACKAGE_EVENTS = 11  # events per packet (macroOnePackageEventCountMax): 5 + 5*11 = 60 bytes
MACRO_MAX_MS = 4095
LEGION_KEY = 0xC2
# Buttons a paddle (or a macro step) can press: code -> name. The firmware takes only buttons the
# controller has; anything else is stored as A.
TARGETS = [
    (0xB4, "A"), (0xB5, "B"), (0xB7, "X"), (0xB8, "Y"),
    (0xBA, "LB"), (0xBB, "RB"), (0xBE, "LT"), (0xBF, "RT"),
    (0xC0, "L3"), (0xC1, "R3"), (0xBC, "View"), (0xBD, "Menu"), (0xC2, "Legion"),
    (0xB0, "D-pad up"), (0xB1, "D-pad down"), (0xB2, "D-pad left"), (0xB3, "D-pad right"),
    (0xF1, "Left stick up"), (0xF5, "Left stick down"), (0xEF, "Left stick left"), (0xF3, "Left stick right"),
    (0xF9, "Right stick up"), (0xFD, "Right stick down"), (0xF7, "Right stick left"), (0xFB, "Right stick right"),
]
TARGET_NAMES = dict(TARGETS)

FACTORY = {
    **{key: value for key, value in DEADZONES.values()},
    "quick_trigger_left": False,
    "quick_trigger_right": False,
    "dpad_diagonal_lock": False,
    "left_stick_dpad_swap": False,
    "vibration": 3,
    "layout_swapped": False,
}

# G7 with our firmware (130.50): Legion (1) and M (2) LEDs, command 05 l 06 rw colour. Colours are
# the three RGB bits (1 red, 2 green, 4 blue, sums mix them, 0 off); 255 follows the mode again.
G7_PATCHED = "130.50"
G7_LEDS = {1: "led_legion", 2: "led_m"}
G7_LED_BY_KEY = {key: led for led, key in G7_LEDS.items()}
G7_LED_FOLLOW = 0xFF


class G9Error(Exception):
    pass


class G9Unsupported(G9Error):
    def __init__(self, pid):
        self.pid = f"{VENDOR_ID.lower()}:{pid:04x}"
        super().__init__(f"controller {self.pid} is not supported yet")


def sum8(data):
    return sum(data) & 0xFF


def frame(*body):
    """Standard frame: cmd sub len action data... sum8, where len counts the whole frame."""
    body = list(body)
    body.insert(2, len(body) + 2)
    return bytes(body + [sum8(body)])


def _pid(uevent):
    """Product id from HID_ID=0003:00003537:00001129."""
    for line in uevent.splitlines():
        if line.startswith("HID_ID="):
            try:
                return int(line.split(":")[-1], 16)
            except ValueError:
                return None
    return None


def find_pad(root="/", need=None):
    """(hidraw path, product id) of the configuration interface, or (None, None). With need, only a
    pad whose model has that feature."""
    base = os.path.join(root, "sys/class/hidraw")
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return None, None
    for name in names:
        device = os.path.join(base, name, "device")
        try:
            with open(os.path.join(device, "report_descriptor"), "rb") as f:
                descriptor = f.read(3)
            with open(os.path.join(device, "uevent")) as f:
                uevent = f.read().upper()
        except OSError:
            continue
        if VENDOR_ID not in uevent:
            continue
        pid = _pid(uevent)
        model = MODELS.get(pid)
        if model and descriptor == model["page"] and (not need or need in model["features"]):
            return "/dev/" + name, pid
    return None, None


def unsupported_pids(root="/"):
    """Product ids of connected pads with the vendor id and a vendor HID interface (06 xx FF) that
    are not in MODELS."""
    base = os.path.join(root, "sys/class/hidraw")
    found = set()
    try:
        names = os.listdir(base)
    except OSError:
        return []
    for name in names:
        device = os.path.join(base, name, "device")
        try:
            with open(os.path.join(device, "report_descriptor"), "rb") as f:
                descriptor = f.read(3)
            with open(os.path.join(device, "uevent")) as f:
                uevent = f.read().upper()
        except OSError:
            continue
        pid = _pid(uevent)
        if VENDOR_ID in uevent and pid not in MODELS and descriptor[:1] == b"\x06" and descriptor[2:3] == b"\xff":
            found.add(pid)
    return sorted(p for p in found if p is not None)


def find_hidraw(root="/", need=None):
    return find_pad(root, need)[0]


def connected_model():
    path, pid = find_pad()
    return model_of(pid) if path else None


class G9:
    """One open GCM channel. Every request waits for its own reply; other packets are skipped."""

    def __init__(self, path=None, pid=None):
        self.path, self.pid = (path, pid) if path else find_pad()
        if not self.path:
            if others := unsupported_pids():
                raise G9Unsupported(others[0])
            raise G9Error("no Legion controller configuration interface found (is the pad in Android mode?)")
        self.model = model_of(self.pid)
        self.features = tuple(self.model["features"])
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
        self.info_raw = p.hex(" ")  # for models whose version bytes are not known yet (G7)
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

    def rumble(self, strength, seconds=0.25):
        """Run the controller's own motors for a moment (04 + 8 strength bytes, no reply; zeros stop).
        From the Legion app (GcmVibrationUtil). It goes to the pad, not to the tablet."""
        strength = max(0, min(100, int(strength)))
        with self.lock:
            os.write(self.fd, bytes([0x00, 0x04] + [strength] * 8))
            try:
                time.sleep(seconds)
            finally:
                os.write(self.fd, bytes([0x00, 0x04] + [0] * 8))

    # ---- button layout (1E) ----

    def get_layout(self):
        p = self.request([0x1E, 0x00, 0x1E], lambda p: len(p) >= 3 and p[0] == 0x1E and p[2] == sum8(p[:2]))
        return p[1]

    def set_layout(self, swapped):
        value = LAYOUT_SWAPPED if swapped else LAYOUT_STANDARD
        self.request([0x1E, value, sum8([0x1E, value])], lambda p: len(p) >= 3 and p[0] == 0x1E)
        if (got := self.get_layout()) != value:
            raise G9Error(f"layout: wrote {value:#x}, read back {got:#x}")

    # ---- back paddles (1F): what button each one copies ----
    #   read     1F 00 <paddle> 00 00 sum8  ->  1F 00 <paddle> <target> <extra> sum8 (no length byte)
    #   assign   1F 01 <paddle> <target> 00 sum8 (echoed)
    #   unassign 1F 02 <paddle> 00 00 sum8 (echoed)
    # <target> 00 = nothing, FF = macro. The firmware stores codes it does not have as A.

    def _paddle_request(self, op, paddle, target=0):
        body = [0x1F, op, paddle, target, 0x00]
        body.append(sum8(body))
        accept = lambda p: len(p) >= 6 and p[0] == 0x1F and p[1] == op and p[2] == paddle
        return self.request(body, accept)

    def get_paddle(self, paddle):
        p = self._paddle_request(0x00, paddle)
        return MACRO if MACRO in (p[3], p[4]) else p[3]

    def set_paddle(self, paddle, target):
        """target: a code from TARGETS, or 0 to unassign. A macro on the paddle is deleted first."""
        if paddle not in self.model["paddles"]:
            raise G9Error(f"no paddle {paddle}")
        if target and target not in TARGET_NAMES:
            raise G9Error(f"paddle {paddle}: unknown target {target:#x}")
        if "macros" in self.features and (self.get_paddle(paddle) == MACRO or self.get_macro(paddle)["events"]):
            self.delete_macro(paddle)
        if target:
            self._paddle_request(0x01, paddle, target)
        else:
            self._paddle_request(0x02, paddle)
        if (got := self.get_paddle(paddle)) != target:
            raise G9Error(f"paddle {paddle}: wrote {target:#x}, read back {got:#x}")

    # ---- macros on the paddles (53) ----
    #   settings  read 53 FD 06 <p> 00 sum8 -> 53 FD 0B <p> 00 <mode> <loop> <pause hi> <pause lo> 00 sum8
    #             write 53 FD 0B <p> 01 <mode> <loop> <pause hi> <pause lo> 00 sum8 (erases the events!)
    #   events    5 bytes each: <pause after the previous key, ms BE16> <target> <held, ms BE16>,
    #             at most 12, at most 11 per packet. As the Legion app does (GcmBtnMacroUtil):
    #             read  53 FE 06 <p> <index> sum8, index from 1 -> 53 <i> <len> <p> <events> sum8;
    #                   i = 00: the only packet, 01, 02...: more follow (ask index + 1), FF: the last.
    #                   Index 0 is never asked: on a macro of more than one packet it makes the
    #                   controller restart.
    #             write 53 <i> <len> <p> <events> sum8, i = 00 for a single packet, else 01, 02... and
    #                   FF for the last; each is answered 53 <i> 06 <p> 00 sum8.
    #   delete    53 FC 05 <p> sum8
    # Saving events turns the paddle into a macro by itself (1F reads FF).

    @staticmethod
    def _macro_accept(sub, paddle):
        def accept(p):
            if len(p) < 5 or p[0] != 0x53 or p[1] != sub or p[3] != paddle:
                return False
            n = p[2]
            return 5 <= n <= len(p) and p[n - 1] == sum8(p[: n - 1])
        return accept

    def get_macro_settings(self, paddle):
        body = [0x53, 0xFD, 0x06, paddle, 0x00]
        p = self.request(body + [sum8(body)], self._macro_accept(0xFD, paddle))
        return {"hold": p[5] == 1, "loop": p[6] == 1, "loop_pause": (p[7] << 8) | p[8]}

    def get_macro_events(self, paddle):
        def accept(p):
            if len(p) < 5 or p[0] != 0x53 or p[3] != paddle or p[1] in (0xFB, 0xFC, 0xFD, 0xFE):
                return False
            n = p[2]
            return 5 <= n <= len(p) and p[n - 1] == sum8(p[: n - 1])

        data = []
        for index in range(1, MACRO_MAX_EVENTS + 1):
            body = [0x53, 0xFE, 0x06, paddle, index]
            p = self.request(body + [sum8(body)], accept)
            data += p[4 : p[2] - 1]
            if p[1] in (0x00, 0xFF):
                break
        else:
            raise G9Error(f"macro on paddle {paddle}: no last packet")
        events = []
        for i in range(0, len(data) - len(data) % 5, 5):
            e = data[i : i + 5]
            events.append({"pause": (e[0] << 8) | e[1], "key": e[2], "hold": (e[3] << 8) | e[4]})
        return events

    def get_macro(self, paddle):
        return {**self.get_macro_settings(paddle), "events": self.get_macro_events(paddle)}

    def delete_macro(self, paddle):
        body = [0x53, 0xFC, 0x05, paddle]
        self.request(body + [sum8(body)], self._macro_accept(0xFC, paddle))

    def set_macro(self, paddle, events, hold=False, loop=False, loop_pause=0):
        """events: [{"pause": ms, "key": code, "hold": ms}], 1 to 12 of them."""
        if "macros" not in self.features:
            raise G9Error(f"the {self.model['name']} has no macros")
        if paddle not in self.model["paddles"]:
            raise G9Error(f"no paddle {paddle}")
        if not 1 <= len(events) <= MACRO_MAX_EVENTS:
            raise G9Error(f"a macro takes 1 to {MACRO_MAX_EVENTS} events")
        clean = []
        for i, e in enumerate(events):
            key, pause, held = int(e["key"]), int(e.get("pause", 0)), int(e.get("hold", 100))
            if key not in TARGET_NAMES:
                raise G9Error(f"macro: unknown key {key:#x}")
            pause = 0 if i == 0 else max(0, min(MACRO_MAX_MS, pause))
            held = max(1, min(MACRO_MAX_MS, held))
            clean.append({"pause": pause, "key": key, "hold": held})
        loop_pause = max(0, min(0xFFFF, int(loop_pause)))
        # Settings first: writing them erases the events.
        body = [0x53, 0xFD, 0x0B, paddle, 0x01, 1 if hold else 0, 1 if loop else 0,
                loop_pause >> 8, loop_pause & 0xFF, 0x00]
        self.request(body + [sum8(body)], self._macro_accept(0xFD, paddle))
        chunks = [clean[i : i + MACRO_PACKAGE_EVENTS] for i in range(0, len(clean), MACRO_PACKAGE_EVENTS)]
        for n, chunk in enumerate(chunks):
            index = 0x00 if len(chunks) == 1 else 0xFF if n == len(chunks) - 1 else n + 1
            data = []
            for e in chunk:
                data += [e["pause"] >> 8, e["pause"] & 0xFF, e["key"], e["hold"] >> 8, e["hold"] & 0xFF]
            body = [0x53, index, 5 + len(data), paddle] + data
            self.request(body + [sum8(body)], self._macro_accept(index, paddle))
        got = self.get_macro(paddle)
        if got["events"] != clean or got["hold"] != bool(hold) or got["loop"] != bool(loop):
            raise G9Error(f"macro on paddle {paddle}: read back differs")

    def paddles(self):
        # Only what each paddle is set to: the macro steps are read on their own (get_macro), when
        # they are shown.
        return {PADDLES[p]: {"paddle": p, "target": self.get_paddle(p)} for p in self.model["paddles"]}

    # ---- Legion button LED (05 08), read only here: g9lights writes it ----

    def get_legion_led(self):
        body = [0x05, 0x08, 0x06, 0x00, LEGION_KEY]
        p = self.request(body + [sum8(body)], self._standard(0x05, 0x08))
        return list(p[5:8])

    # ---- G7: LEDs (patched firmware) and stick calibration ----

    def check_g7_leds(self):
        """Adds the LED feature when the G7 runs our firmware (stock ignores 05)."""
        if self.pid == 0x1129 and "g7_leds" not in self.features and self.info()["firmware"] == G7_PATCHED:
            self.features += ("g7_leds",)

    def get_g7_led(self, led):
        body = [0x05, led, 0x06, 0x00, 0x00]
        return self.request(body + [sum8(body)], self._standard(0x05, led))[4]

    def set_g7_led(self, led, colour):
        if colour != G7_LED_FOLLOW and not 0 <= colour <= 7:
            raise G9Error(f"LED colour {colour}: 0-7 or 255")
        body = [0x05, led, 0x06, 0x01, colour]
        self.request(body + [sum8(body)], self._standard(0x05, led))

    def calibrate(self, step):
        """G7 firmware, GCM 0C: `0C 01 01` takes the centres of the sticks at rest and puts the dead
        zones back to 5/100 and 5-95, then the pad records the sticks' and triggers' ranges;
        `0C 01 02` saves. The pad does not reply."""
        if "calibration" not in self.features or step not in (1, 2):
            raise G9Error("calibration not available on this controller")
        with self.lock:
            self._drain()
            os.write(self.fd, b"\x00" + bytes([0x0C, 0x01, step]))

    # ---- everything at once ----

    def state(self):
        self.check_g7_leds()
        s = {"connected": True, "device": self.path, "model": self.model["name"],
             "pid": f"{VENDOR_ID.lower()}:{self.pid:04x}" if self.pid is not None else None,
             "features": list(self.features), **self.info()}
        for zone, (key, _) in DEADZONES.items():
            s[key] = self.get_deadzone(zone)
        s["quick_trigger_left"], s["quick_trigger_right"] = self.get_quick_trigger()
        for fn, key in DPAD_FUNCTIONS.items():
            s[key] = self.get_dpad(fn)
        if "vibration" in self.features:
            left, right = self.get_vibration()
            s["vibration_left"], s["vibration_right"] = left, right
            s["vibration"] = min(range(5), key=lambda i: abs(VIBRATION_LEVELS[i] - max(left, right)))
        s["layout_swapped"] = self.get_layout() == LAYOUT_SWAPPED
        if "g7_leds" in self.features:
            for led, key in G7_LEDS.items():
                s[key] = self.get_g7_led(led)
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
        elif key == "vibration" and "vibration" in self.features:
            level = VIBRATION_LEVELS[int(value)]
            self.set_vibration(level, level)
        elif key == "layout_swapped":
            self.set_layout(bool(value))
        elif key in G7_LED_BY_KEY:
            self.check_g7_leds()
            if "g7_leds" not in self.features:
                raise G9Error("the LED colours need the patched G7 firmware")
            self.set_g7_led(G7_LED_BY_KEY[key], int(value))
        elif key == "calibration":
            self.calibrate(int(value))
        else:
            raise G9Error(f"unknown setting {key}")

    def factory_defaults(self):
        """Rewrite each setting with its factory value, as the official app does. Lights are left alone."""
        for key, value in {**FACTORY, **self.model.get("factory", {})}.items():
            if key != "vibration" or "vibration" in self.features:
                self.apply(key, value)


def main(argv):
    if len(argv) >= 1 and argv[0] == "dump":
        with G9() as g9:
            extra = {"legion_led": g9.get_legion_led()} if "lights" in g9.features else {}
            print(json.dumps({**g9.state(), "paddles": g9.paddles(), **extra, "info_raw": g9.info_raw},
                             indent=2))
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
