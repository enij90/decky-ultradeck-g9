import asyncio
import json
import os
import pwd
import subprocess
import sys

import decky

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "py_modules"))
import buttonmap  # noqa: E402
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


def _with_pad(work):
    """Open the pad, run work(g9), close it. Errors come back as {"error": ...}."""
    try:
        with g9gcm.G9() as g9:
            return work(g9)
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
            if key == "vibration" and int(value) > 0:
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

    async def set_paddle(self, paddle, target):
        def work(g9):
            g9.set_paddle(int(paddle), int(target))
            return self._paddles(g9)

        decky.logger.info("G9: paddle %s -> %#x", paddle, int(target))
        return await asyncio.to_thread(_with_pad, work)

    # ---- Legion / M swap (InputPlumber) ----

    async def get_button_swap(self):
        return {"swapped": buttonmap.is_swapped(), "error": None}

    async def set_button_swap(self, on):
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
        self.leds.zones(colors, self.lights["brightness"], self.lights["per_led"])

    def _legion_hsb(self):
        lights = self.lights
        if lights["legion"] == "off":
            return [0, 0, 1]  # B 0 is stored as 1 anyway
        if lights["legion"] == "color":
            hue, saturation, value = g9lights.rgb_to_hsb(lights["legion_color"])
            return [hue, saturation, max(1, g9lights.scale(lights["legion_brightness"], value))]
        return None

    async def _apply_lights(self):
        lights = self.lights
        mode = lights["mode"]
        self.leds.legion_hsb = self._legion_hsb()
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
        return {**self.lights, "ambilight_status": self.ambilight.status, "error": self.leds.last_error}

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
        self.leds.close()  # the pad may come back as a new hidraw node
        await self._apply_lights()

    # ---- lifecycle ----

    async def _main(self):
        self.lights = self._load()
        self.leds = G9Lights()
        runtime_dir, uid, gid = _user()
        self.ambilight = Ambilight(self._apply_zones, runtime_dir, uid, gid)
        decky.logger.info("UltraDeck G9 loaded, lights mode %s", self.lights["mode"])
        await self._apply_lights()
        try:
            if await asyncio.to_thread(buttonmap.refresh):
                decky.logger.info("G9: Legion/M swap map rebuilt from the updated system map")
        except (buttonmap.ButtonMapError, OSError, subprocess.SubprocessError) as e:
            decky.logger.warning("G9 button swap: %s", e)

    async def _unload(self):
        await self.ambilight.stop()
        self.leds.close()
