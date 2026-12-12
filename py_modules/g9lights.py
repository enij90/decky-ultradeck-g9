"""Lights of the Lenovo Legion G9: the two grip strips, the Legion (Home) button and per-LED mode.

Strip command (GCM 05 0C), one per strip, report-ID-less output report:
    05 0C 0C 01 <strip> H S B <effect> <speed> <b10> sum8
strips 1 (left) and 2 (right); H is the hue scaled to a byte, S and B 0-100;
effects 01 solid, 02 breathing, 04 rainbow, FF off. Byte 10 sets the rainbow's brightness.
Legion button (GCM 05 08): 05 08 0A 01 C2 H S B 01 sum8, solid only. It follows the grips unless
legion_hsb gives it a color of its own.

Per-LED mode needs the per-LED firmware patch (github.com/enij90/legion-g9-firmware): a solid command
on strip 0 whose speed byte is 0xE0 + channel sets that one LED. Any normal strip command leaves it.

Packet layout and per-LED handling adapted from Colores (py_modules/armada_rgb.py),
Copyright (C) 2026 Hooandee and contributors, GPL-3.0-or-later.
"""

import os
import threading
import time

from g9gcm import find_hidraw

SOLID, BREATHING, RAINBOW, OFF = 0x01, 0x02, 0x04, 0xFF
EFFECTS = {"static": SOLID, "breathing": BREATHING, "rainbow": RAINBOW}
STRIPS = (1, 2)
LEGION_KEY = 0xC2

PERLED_STRIP = 0
PERLED_BASE = 0xE0
# Channels top-down along each grip; the right grip's channels run bottom-up.
PERLED_LEFT = (7, 8, 9, 10, 11)
PERLED_RIGHT = (4, 3, 2, 1, 0)
PERLED_CHANNELS = PERLED_LEFT + PERLED_RIGHT
# The two halves of the Legion button, which the firmware keeps in step with channel 3.
PERLED_LEGION = (5, 6)
PERLED_LEGION_SOURCE = 3
# Resend every LED this often even if unchanged, to recover after a reconnect.
PERLED_REFRESH_S = 2.0
# A LED this dim (percent) shows as a faint white: treat it as off and stretch the rest.
PERLED_BLACK = 12


def rgb_to_hsb(color):
    """RGB 0-255 -> [hue byte, saturation %, brightness %]."""
    r, g, b = (max(0, min(255, int(c))) for c in color)
    high, low = max(r, g, b), min(r, g, b)
    delta = high - low
    if delta == 0:
        hue = 0.0
    elif high == r:
        hue = 60.0 * (((g - b) / delta) % 6)
    elif high == g:
        hue = 60.0 * ((b - r) / delta + 2)
    else:
        hue = 60.0 * ((r - g) / delta + 4)
    saturation = 0 if high == 0 else round(delta / high * 100)
    return [round(hue / 360 * 255) % 256, saturation, round(high / 255 * 100)]


def percent_to_byte(percent):
    return (max(0, min(100, int(percent))) * 255 + 50) // 100


def scale(percent, value):
    return (max(0, min(100, int(percent))) * value + 50) // 100


def _report(payload):
    return bytes([0x00, *payload, sum(payload) & 0xFF])


def strip_packet(strip, hsb, effect, speed=0x80, b10=0xFF):
    return _report([0x05, 0x0C, 0x0C, 0x01, strip, *hsb, effect, speed, b10])


def key_packet(hsb):
    return _report([0x05, 0x08, 0x0A, 0x01, LEGION_KEY, *hsb, SOLID])


def perled_packet(channel, hsb):
    hue, saturation, value = hsb
    return _report([0x05, 0x0C, 0x0C, 0x01, PERLED_STRIP, hue, saturation, max(1, value), SOLID,
                    PERLED_BASE + channel, 0xFF])


def _perled_value(value):
    return round(max(0, value - PERLED_BLACK) * 100 / (100 - PERLED_BLACK))


class G9Lights:
    """Writes light commands; keeps the hidraw node open between frames (reopening is slow)."""

    def __init__(self):
        self._fd = None
        self._lock = threading.Lock()
        self._sent = {}
        self._sent_at = 0.0
        self.last_error = None
        # None: the Legion button follows the grips. Otherwise its own [H, S, B].
        self.legion_hsb = None

    def close(self):
        with self._lock:
            self._close()

    def _close(self):
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None

    def _write_all(self, packets):
        if self._fd is None:
            path = find_hidraw(need="lights")
            if path is None:
                raise FileNotFoundError("controller not connected")
            self._fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CLOEXEC)
        for packet in packets:
            os.write(self._fd, packet)

    def _send(self, packets):
        with self._lock:
            try:
                self._write_all(packets)
            except OSError:
                # Unplugged, re-enumerated or switched mode: look for it again once.
                self._close()
                try:
                    self._write_all(packets)
                except OSError as error:
                    self._close()
                    self._sent = {}
                    self.last_error = str(error)
                    return False
        self.last_error = None
        return True

    # ---- whole strips: static / breathing / rainbow / off ----

    def off(self):
        self._sent = {}
        packets = [strip_packet(s, [0, 0, 0], OFF) for s in STRIPS]
        packets.append(key_packet(self.legion_hsb or [0, 0, 1]))
        return self._send(packets)

    def legion(self):
        """Write the Legion button's own color, if it has one."""
        if self.legion_hsb is None:
            return True
        return self._send([key_packet(self.legion_hsb)])

    def effect(self, mode, color, brightness, speed, legion_button=True):
        """mode: static, breathing or rainbow. brightness and speed in percent."""
        self._sent = {}
        hue, saturation, value = rgb_to_hsb(color)
        hsb = [hue, saturation, scale(brightness, value)]
        packets = [
            strip_packet(s, hsb, EFFECTS[mode], percent_to_byte(speed), percent_to_byte(brightness))
            for s in STRIPS
        ]
        if self.legion_hsb is not None:
            packets.append(key_packet(self.legion_hsb))
        elif legion_button:
            # The button only does a solid color: it keeps the effect's base color.
            packets.append(key_packet([hue, saturation, max(1, hsb[2])]))
        return self._send(packets)

    # ---- one color per LED (ambilight) ----

    def zones(self, colors, brightness, per_led=True):
        """colors: 10 RGB tuples, left grip top-down then right grip top-down."""
        if not per_led:
            left = _average(colors[:5])
            right = _average(colors[5:])
            packets = []
            for strip, color in ((1, left), (2, right)):
                hue, saturation, value = rgb_to_hsb(color)
                hsb = [hue, saturation, scale(brightness, value)]
                packets.append(strip_packet(strip, hsb, SOLID))
                if strip == 2 and self.legion_hsb is None:
                    packets.append(key_packet([hue, saturation, max(1, hsb[2])]))
            return self._send(packets)

        now = time.monotonic()
        refresh = now - self._sent_at >= PERLED_REFRESH_S
        changed = []
        for channel, color in zip(PERLED_CHANNELS, colors):
            hue, saturation, value = rgb_to_hsb(color)
            hsb = (hue, saturation, scale(brightness, _perled_value(value)))
            if refresh or self._sent.get(channel) != hsb:
                changed.append((channel, hsb))
        if not changed:
            return True
        packets = [perled_packet(c, hsb) for c, hsb in changed]
        if self.legion_hsb is not None and any(c == PERLED_LEGION_SOURCE for c, _ in changed):
            # The firmware copies channel 3 onto the Legion button: paint it over again.
            packets += [perled_packet(c, self.legion_hsb) for c in PERLED_LEGION]
        if not self._send(packets):
            return False
        for channel, hsb in changed:
            self._sent[channel] = hsb
        if refresh:
            self._sent_at = now
        return True


def _average(colors):
    n = max(1, len(colors))
    return tuple(sum(c[i] for c in colors) // n for i in range(3))
