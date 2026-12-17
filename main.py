import asyncio
import json
import os
import pwd
import subprocess
import sys

import decky

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "py_modules"))
import buttonmap  # noqa: E402
import g9firmware  # noqa: E402
import g9gcm  # noqa: E402
from ambilight import Ambilight  # noqa: E402
import g9lights  # noqa: E402
from g9lights import G9Lights  # noqa: E402

LIGHT_MODES = ("untouched", "off", "static", "breathing", "rainbow", "ambilight")
DEFAULT_LIGHTS = {
    # "untouched" leaves the lights to the controller (or to another plugin) until a mode is chosen.
    "mode": "untouched",
    "color": [0, 160, 255],
    "brightness": 100,
    "speed": 50,
    "per_led": False,
    "vividness": 27,
    "smoothing": 75,
    "fps": 10,
    # Legion button: "follow" the grips, its own "color", or "off".
    "legion": "follow",
    "legion_color": [255, 255, 255],
    "legion_brightness": 100,
}
LEGION_MODES = ("follow", "color", "off")


UPDATING = "Firmware update in progress: the controller is not available"
updater = None  # g9firmware.Updater, made in _main


def _updating():
    return updater is not None and updater.active


# Paddles whose macro steps the controller did not give back, after answering for the same paddle's
# settings: not read again on their own, in case the steps make it restart. (Asking for packet 0
# did that with macros of more than 11 steps; the steps are now asked for from packet 1, as the Legion
# app does. The file has a new name so that paddles marked by that old bug are read again.)
class _PaddleSet(set):
    """A set of paddle numbers kept in the plugin's settings, so it outlives a restart."""

    def _path(self):
        return os.path.join(decky.DECKY_PLUGIN_SETTINGS_DIR, "macro_read_failures.json")

    def load(self):
        try:
            with open(self._path()) as f:
                self.update(int(x) for x in json.load(f))
        except (OSError, ValueError, TypeError):
            pass

    def _save(self):
        try:
            with open(self._path(), "w") as f:
                json.dump(sorted(self), f)
        except OSError:
            pass

    def add(self, x):
        super().add(x)
        self._save()

    def discard(self, x):
        super().discard(x)
        self._save()


UNREADABLE_MACROS = _PaddleSet()


def _with_pad(work):
    """Open the pad, run work(g9), close it. Errors come back as {"error": ...}."""
    if _updating():
        return {"connected": False, "error": UPDATING}
    try:
        with g9gcm.G9() as g9:
            return work(g9)
    except g9gcm.G9Unsupported as e:
        return {"connected": False, "unsupported": e.pid, "error": str(e)}
    except (g9gcm.G9Error, OSError) as e:
        decky.logger.warning("G9: %s", e)
        return {"connected": False, "error": str(e)}


def _user():
    try:
        entry = pwd.getpwnam(decky.DECKY_USER)
        return f"/run/user/{entry.pw_uid}", entry.pw_uid, entry.pw_gid
    except (KeyError, AttributeError):
        return None, None, None


class Plugin:
    # ---- controller settings ----

    async def get_state(self):
        return await asyncio.to_thread(_with_pad, lambda g9: g9.state())

    async def set_setting(self, key, value):
        def work(g9):
            g9.apply(key, value)
            if key == "vibration" and int(value) > 0 and "vibration" in g9.features:
                # Let the new strength be felt. The pad scales its motors by the stored grip level
                # (at 0 they stay still), so this goes after the write, at full strength.
                g9.rumble(100)
            return g9.state()

        decky.logger.info("G9: set %s = %s", key, value)
        return await asyncio.to_thread(_with_pad, work)

    async def factory_defaults(self):
        def work(g9):
            g9.factory_defaults()
            return g9.state()

        decky.logger.info("G9: factory defaults")
        return await asyncio.to_thread(_with_pad, work)

    # ---- back paddles ----

    @staticmethod
    def _paddles(g9):
        return {"connected": True, "paddles": g9.paddles(),
                "targets": [{"code": c, "name": n} for c, n in g9gcm.TARGETS]}

    async def get_paddles(self):
        return await asyncio.to_thread(_with_pad, self._paddles)

    async def get_macro(self, paddle, force=False):
        """The steps of the macro on a paddle. A macro the controller restarted or went silent on is
        not asked for again (it would restart again) until a new recording, a change from here, or
        force (the user asking to try again)."""
        paddle = int(paddle)
        if paddle in UNREADABLE_MACROS and not force:
            return {"connected": True, "unreadable": True}
        decky.logger.info("G9: reading the macro on paddle %s", paddle)

        def work():
            try:
                with g9gcm.G9() as g9:
                    settings = g9.get_macro_settings(paddle)
                    try:
                        events = g9.get_macro_events(paddle)
                    except (g9gcm.G9Error, OSError) as e:
                        # The pad answered for this paddle, then not for its steps.
                        decky.logger.warning("G9: macro on paddle %s cannot be read: %s", paddle, e)
                        UNREADABLE_MACROS.add(paddle)
                        return {"connected": True, "unreadable": True}
            except (g9gcm.G9Error, OSError) as e:
                # Not answering at all (restarting, unplugged): nothing is marked.
                decky.logger.warning("G9: %s", e)
                return {"connected": False, "error": str(e)}
            UNREADABLE_MACROS.discard(paddle)
            return {"connected": True, "macro": {**settings, "events": events}}

        if _updating():
            return {"connected": False, "error": UPDATING}
        return await asyncio.to_thread(work)

    async def set_macro_options(self, paddle, hold, loop):
        """Turn Hold / Loop on or off for the macro on a paddle. The controller erases the steps when
        these change, so the steps it holds are written again with them."""
        def work(g9):
            macro = g9.get_macro(int(paddle))
            if not macro["events"]:
                raise g9gcm.G9Error("this paddle has no macro")
            g9.set_macro(int(paddle), macro["events"], bool(hold), bool(loop), macro["loop_pause"])
            return self._paddles(g9)

        decky.logger.info("G9: macro on paddle %s: hold %s, loop %s", paddle, hold, loop)
        return await asyncio.to_thread(_with_pad, work)

    async def remove_macro_step(self, paddle, index):
        """Take one step out of the macro on a paddle; with none left the paddle goes back to Nothing."""
        def work(g9):
            macro = g9.get_macro(int(paddle))
            events = [e for i, e in enumerate(macro["events"]) if i != int(index)]
            if len(events) == len(macro["events"]):
                raise g9gcm.G9Error("no such step")
            if events:
                events[0] = {**events[0], "pause": 0}
                g9.set_macro(int(paddle), events, macro["hold"], macro["loop"], macro["loop_pause"])
            else:
                g9.set_paddle(int(paddle), 0)
            return self._paddles(g9)

        decky.logger.info("G9: macro on paddle %s: removing step %s", paddle, index)
        return await asyncio.to_thread(_with_pad, work)

    async def set_paddle(self, paddle, target):
        def work(g9):
            g9.set_paddle(int(paddle), int(target))
            UNREADABLE_MACROS.discard(int(paddle))
            return self._paddles(g9)

        decky.logger.info("G9: paddle %s -> %#x", paddle, int(target))
        return await asyncio.to_thread(_with_pad, work)

    # ---- Legion / M swap (InputPlumber) ----

    async def get_button_swap(self):
        return {"swapped": buttonmap.is_swapped(), "error": None}

    async def set_button_swap(self, on):
        if _updating():
            return {"swapped": buttonmap.is_swapped(), "error": UPDATING}
        decky.logger.info("G9: swap Legion and M = %s", on)
        try:
            await asyncio.to_thread(buttonmap.set_swapped, bool(on))
            error = None
        except (buttonmap.ButtonMapError, OSError, subprocess.SubprocessError) as e:
            decky.logger.warning("G9 button swap: %s", e)
            error = str(e)
        return {"swapped": buttonmap.is_swapped(), "error": error}

    # ---- lights ----

    def _settings_path(self):
        return os.path.join(decky.DECKY_PLUGIN_SETTINGS_DIR, "lights.json")

    def _load(self):
        try:
            with open(self._settings_path()) as f:
                stored = json.load(f)
        except (OSError, ValueError):
            stored = {}
        lights = {**DEFAULT_LIGHTS, **{k: v for k, v in stored.items() if k in DEFAULT_LIGHTS}}
        if lights["mode"] not in LIGHT_MODES:
            lights["mode"] = "untouched"
        if lights["legion"] not in LEGION_MODES:
            lights["legion"] = "follow"
        return lights

    def _save(self):
        os.makedirs(decky.DECKY_PLUGIN_SETTINGS_DIR, exist_ok=True)
        tmp = self._settings_path() + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.lights, f)
        os.replace(tmp, self._settings_path())

    def _ambilight_options(self):
        lights = self.lights
        return {
            "saturation": 1.0 + lights["vividness"] / 100 * 1.5,
            "smoothing": lights["smoothing"],
            "fps": lights["fps"],
            "fallback": tuple(lights["color"]),
        }

    def _apply_zones(self, colors):
        # On the stock firmware each per-LED command paints the whole grip: one color per grip there.
        per_led = self.lights["per_led"] and self.fw_kind != "stock"
        self.leds.zones(colors, self.lights["brightness"], per_led)

    def _legion_hsb(self):
        lights = self.lights
        if lights["legion"] == "off":
            return [0, 0, 1]  # B 0 is stored as 1 anyway
        if lights["legion"] == "color":
            hue, saturation, value = g9lights.rgb_to_hsb(lights["legion_color"])
            return [hue, saturation, max(1, g9lights.scale(lights["legion_brightness"], value))]
        return None

    async def _apply_lights(self, after_update=False):
        if _updating() and not after_update:
            return  # saved, and applied when the update is over
        lights = self.lights
        mode = lights["mode"]
        self.leds.legion_hsb = self._legion_hsb()
        model = await asyncio.to_thread(g9gcm.connected_model)
        if model and "lights" not in model["features"]:
            mode = "untouched"  # a pad without lights (G7): the saved mode waits for a G9
            self.leds.legion_hsb = None
        if mode != "ambilight" and self.ambilight.running:
            await self.ambilight.stop()
        if mode in ("untouched", "ambilight") and self.leds.legion_hsb is not None:
            # Ambilight and "not controlled" leave the button alone: give it its color once.
            if not await asyncio.to_thread(self.leds.legion):
                decky.logger.warning("G9 lights: %s", self.leds.last_error)
        if mode == "untouched":
            return
        if mode == "ambilight":
            if self.ambilight.running:
                self.ambilight.set_options(self._ambilight_options())
            else:
                self.ambilight.start(self._ambilight_options())
            return
        if mode == "off":
            ok = await asyncio.to_thread(self.leds.off)
        else:
            ok = await asyncio.to_thread(
                self.leds.effect, mode, lights["color"], lights["brightness"], lights["speed"])
        if not ok:
            decky.logger.warning("G9 lights: %s", self.leds.last_error)

    def _lights_state(self):
        return {**self.lights, "ambilight_status": self.ambilight.status, "error": self.leds.last_error,
                "paused": _updating(), "firmware": self.fw_kind}

    async def get_lights(self):
        return self._lights_state()

    async def set_lights(self, changes):
        for key, value in (changes or {}).items():
            if key in DEFAULT_LIGHTS:
                self.lights[key] = value
        if self.lights["mode"] not in LIGHT_MODES:
            self.lights["mode"] = "untouched"
        if self.lights["legion"] not in LEGION_MODES:
            self.lights["legion"] = "follow"
        self._save()
        decky.logger.info("G9 lights: %s", changes)
        await self._apply_lights()
        return self._lights_state()

    async def prepare_suspend(self):
        if self.ambilight.running:
            await self.ambilight.stop()
            decky.logger.info("G9 lights: ambilight stopped for suspend")

    async def resume(self):
        if _updating():
            return
        self.leds.close()
        await asyncio.to_thread(self._firmware_kind)  # the pad may come back as a new hidraw node
        await self._apply_lights()

    # ---- firmware ----

    def _pause_for_update(self):
        """In the update thread: stop Ambilight and every write of ours to the pad (as "Not
        controlled"), without changing the saved mode."""
        future = asyncio.run_coroutine_threadsafe(self.ambilight.stop(), self.loop)
        future.result(timeout=15)
        self.leds.close()
        decky.logger.info("G9 firmware: lights and settings paused")

    def _resume_after_update(self):
        def again():
            self.leds.close()  # the pad comes back as a new hidraw node
            self._firmware_kind()
            return self._apply_lights(after_update=True)

        asyncio.run_coroutine_threadsafe(again(), self.loop).result(timeout=30)
        decky.logger.info("G9 firmware: lights and settings resumed")

    def _firmware_kind(self):
        """"patched", "stock", or None when it cannot be told (pad missing or in its bootloader)."""
        info = g9firmware.detect()
        if info["mode"] == "running" and info["patched"] is not None:
            self.fw_kind = "patched" if info["patched"] else "stock"
        elif info["mode"] is None or info["mode"] == "bootloader":
            self.fw_kind = None
        return info

    async def get_firmware(self):
        info = await asyncio.to_thread(self._firmware_kind)
        return {**info, "job": dict(updater.state), "last_attempt": updater.last_attempt()}

    async def install_firmware(self, model, target):
        decky.logger.info("G9 firmware: install %s on G9 %s (flash enabled: %s)",
                          target, model, g9firmware.FLASH_ENABLED)
        try:
            updater.start(str(model), str(target), self._pause_for_update, self._resume_after_update)
            error = None
        except g9firmware.FirmwareError as e:
            error = str(e)
        return {"job": dict(updater.state), "error": error}

    # ---- lifecycle ----

    async def _main(self):
        global updater
        self.loop = asyncio.get_running_loop()
        updater = g9firmware.Updater(
            os.path.join(decky.DECKY_PLUGIN_RUNTIME_DIR, "firmware"),
            os.path.join(decky.DECKY_PLUGIN_SETTINGS_DIR, "firmware.json"),
            decky.logger.info)
        self.fw_kind = None
        UNREADABLE_MACROS.load()
        self.lights = self._load()
        self.leds = G9Lights()
        runtime_dir, uid, gid = _user()
        self.ambilight = Ambilight(self._apply_zones, runtime_dir, uid, gid)
        decky.logger.info("UltraDeck G9 loaded, lights mode %s", self.lights["mode"])
        info = await asyncio.to_thread(self._firmware_kind)
        decky.logger.info("G9 firmware: %s", self.fw_kind or "not recognised")
        if info["mode"] == "bootloader":
            decky.logger.warning("G9 firmware: the controller is in its bootloader (%s): an update was "
                                 "interrupted, it can be resumed from the Firmware tab", info["pid"])
        await self._apply_lights()
        try:
            if await asyncio.to_thread(buttonmap.refresh):
                decky.logger.info("G9: Legion/M swap map rebuilt from the updated system map")
        except (buttonmap.ButtonMapError, OSError, subprocess.SubprocessError) as e:
            decky.logger.warning("G9 button swap: %s", e)

    async def _unload(self):
        await self.ambilight.stop()
        self.leds.close()
