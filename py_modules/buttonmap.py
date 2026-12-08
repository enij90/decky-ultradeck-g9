"""Swap the Legion and M buttons of the Legion G9 in InputPlumber.

InputPlumber's G9 capability map sends the Legion button (BTN_MODE) to Guide (the Steam button) and
M (BTN_TRIGGER_HAPPY3, with the patched firmware) to QuickAccess. The swap is a copy of the system map
with those two targets exchanged, in /etc, which InputPlumber reads before /usr. Turning it off
deletes that copy. Either way InputPlumber is restarted so it loads the map again.
"""

import os
import subprocess

SYSTEM_MAP = "/usr/share/inputplumber/capability_maps/lenovo_legion_g9.yaml"
OVERRIDE = "/etc/inputplumber/capability_maps.d/zz-lenovo_legion_g9.yaml"
MARKER = "# Written by the UltraDeck G9 Decky plugin: Legion and M swapped. Delete it to undo.\n"
# Files written before the plugin was renamed carry this one.
OLD_MARKERS = ("# Written by the G9 Settings Decky plugin: Legion and M swapped. Delete it to undo.\n",)

LEGION = ("BTN_MODE", "Guide")
M = ("BTN_TRIGGER_HAPPY3", "QuickAccess")


class ButtonMapError(Exception):
    pass


def _block(code, button):
    return (f"          event_code: {code}\n"
            "          value_type: button\n"
            "    target_event:\n"
            "      gamepad:\n"
            f"        button: {button}")


def _read(path):
    try:
        with open(path) as f:
            return f.read()
    except FileNotFoundError:
        return None


def swapped_map(system):
    legion, m = _block(*LEGION), _block(*M)
    if system.count(legion) != 1 or system.count(m) != 1:
        raise ButtonMapError("the system button map is not the one this plugin knows")
    out = system.replace(legion, _block(LEGION[0], M[1])).replace(m, _block(M[0], LEGION[1]))
    return MARKER + out


def _has_marker(text):
    first = text.split("\n", 1)[0] + "\n"
    return first in (MARKER,) + OLD_MARKERS or (
        first.startswith("# Written by the ") and "Legion and M swapped" in first)


def _is_ours(text):
    """Our file (any version of the marker), or the same swap without it (made by hand)."""
    if text is None:
        return False
    if _has_marker(text):
        return True
    system = _read(SYSTEM_MAP)
    try:
        return system is not None and text == swapped_map(system)[len(MARKER):]
    except ButtonMapError:
        return False


def is_swapped():
    text = _read(OVERRIDE)
    return text is not None and _block(LEGION[0], M[1]) in text


def _restart():
    subprocess.run(["systemctl", "restart", "inputplumber"], check=True, timeout=30)


def set_swapped(on):
    """Returns True when InputPlumber was restarted."""
    current = _read(OVERRIDE)
    if on:
        system = _read(SYSTEM_MAP)
        if system is None:
            raise ButtonMapError("InputPlumber's G9 map was not found")
        if current is not None and not _is_ours(current):
            raise ButtonMapError(f"{OVERRIDE} exists and was not written by this plugin")
        wanted = swapped_map(system)
        if current == wanted:
            return False
        os.makedirs(os.path.dirname(OVERRIDE), exist_ok=True)
        tmp = OVERRIDE + ".tmp"
        with open(tmp, "w") as f:
            f.write(wanted)
        os.replace(tmp, OVERRIDE)
    else:
        if current is None:
            return False
        if not _is_ours(current):
            raise ButtonMapError(f"{OVERRIDE} was not written by this plugin: left alone")
        os.remove(OVERRIDE)
    _restart()
    return True


def refresh():
    """After a system update the copy may be older than the system map: rebuild it."""
    current = _read(OVERRIDE)
    if current is None or not _has_marker(current):
        return False
    system = _read(SYSTEM_MAP)
    if system is None:
        return False
    wanted = swapped_map(system)
    if current == wanted:
        return False
    with open(OVERRIDE, "w") as f:
        f.write(wanted)
    _restart()
    return True
