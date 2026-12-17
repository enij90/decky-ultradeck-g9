"""Firmware tab: recognise the G9, build the patched (or stock) image and flash it.

The work itself is done by two files copied unchanged from legion-g9-firmware/tools:
  g9fw.py     downloads the official zip from Lenovo, checks it and applies the patches
  g9flash.py  talks to the bootloader over USB HID, with all its safety checks
Both report errors with sys.exit; here they become FirmwareError. The Lenovo firmware is never part
of the plugin: it is downloaded when needed into a cache folder and checked against its hash.
"""

import glob
import hashlib
import json
import os
import ssl
import sys
import threading
import time
import urllib.request

import g7flash
import g7fw
import g9flash
import g9fw

# Writing to a real controller stays off until g9flash.py has been tried on a real pad. While it is
# off, "install" does everything up to the flash (download, patches, hash checks, image checks) and
# then runs the flash against g9flash's bootloader simulator: the controller is not touched.
FLASH_ENABLED = True

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# ota.bin of the patched image (per-LED + paddles), as built by g9fw.py build: README of the firmware.
PATCHED_SHA256 = {
    "2025": "26fec09042162c09aa80fe9878034ba1ef2ec521ed29c667ef0fa3aede014e60",
    "2026": "b2eecd8d58fcf4184d6e99cd73dc120f7d4e0c755fb1fa0ba534e44bfaccf3bf",
    "g7": g7fw.PATCHED_SHA256,
}
G7 = "g7"
MODELS = ("2025", "2026", G7)
TARGETS = ("patched", "stock")

# The patched firmware adds M (and the paddles) as buttons of their own; M is BTN_TRIGGER_HAPPY3.
BTN_TRIGGER_HAPPY3 = 0x2C2
PADDLE_KEYS = ("BTN_TRIGGER_HAPPY1", "BTN_TRIGGER_HAPPY2", "BTN_TRIGGER_HAPPY3")

IP_DEVICES = ("/usr/share/inputplumber/devices", "/etc/inputplumber/devices.d")
IP_MAPS = ("/usr/share/inputplumber/capability_maps", "/etc/inputplumber/capability_maps.d")


class FirmwareError(Exception):
    pass


def _guard(fn, *args, **kwargs):
    """Run a g9fw/g9flash function; its sys.exit becomes FirmwareError."""
    try:
        return fn(*args, **kwargs)
    except SystemExit as e:
        raise FirmwareError(str(e.code)) from None


def _read(path, mode="r"):
    try:
        with open(path, mode) as f:
            return f.read()
    except OSError:
        return None


# ---- recognising the controller ----

def _usb_pids():
    """Product ids of the G9s on USB (also when no hidraw node shows up)."""
    pids = []
    for dev in glob.glob("/sys/bus/usb/devices/*"):
        vid, pid = _read(f"{dev}/idVendor"), _read(f"{dev}/idProduct")
        if vid and pid and int(vid, 16) == g9flash.VID:
            pids.append(int(pid, 16))
    return pids


def _has_key(bitmap, code):
    """sysfs capabilities/key: hex words, most significant first, one unsigned long each."""
    words = bitmap.split()[::-1]
    index, bit = divmod(code, 64 if sys.maxsize > 2 ** 32 else 32)
    return index < len(words) and bool(int(words[index], 16) >> bit & 1)


def patched_buttons(pid):
    """True when the pad's own evdev device has M (BTN_TRIGGER_HAPPY3): the patched firmware.
    False when the pad is there but without it, None when no evdev device of the pad is found."""
    seen = False
    for node in glob.glob("/sys/class/input/input*"):
        vid, prod, bus = (_read(f"{node}/id/{k}") for k in ("vendor", "product", "bustype"))
        if not vid or int(vid, 16) != g9flash.VID or int(prod, 16) != pid or int(bus, 16) != 0x03:
            continue  # InputPlumber's virtual pads are not on USB
        keys = _read(f"{node}/capabilities/key")
        if keys is None:
            continue
        seen = True
        if _has_key(keys, BTN_TRIGGER_HAPPY3):
            return True
    return False if seen else None


def inputplumber_profile(pid):
    """Does InputPlumber know this pad, and does its map send the paddles and M on?
    Returns dict(profile=bool, buttons=bool or None), or None when InputPlumber is not installed."""
    if not any(os.path.isdir(d) for d in IP_DEVICES):
        return None
    want = f"{pid:04x}"
    map_ids = []
    for path in sorted(p for d in IP_DEVICES for p in glob.glob(f"{d}/*.yaml")):
        text = (_read(path) or "").lower()
        if "3537" in text and (f"0x{want}" in text or f"product_id: {pid}" in text or f'"{want}"' in text):
            map_ids += [line.split(":", 1)[1].strip().strip("\"'")
                        for line in text.splitlines() if line.strip().startswith("capability_map_id:")]
            map_ids.append("")  # matched even without a map of its own
    if not map_ids:
        return dict(profile=False, buttons=False)
    ids = {i for i in map_ids if i}
    if not ids:
        return dict(profile=True, buttons=None)
    for path in sorted(p for d in IP_MAPS for p in glob.glob(f"{d}/*.yaml")):
        text = _read(path) or ""
        own = next((line.split(":", 1)[1].strip().strip("\"'").lower()
                    for line in text.splitlines() if line.startswith("id:")), None)
        if own in ids:
            return dict(profile=True, buttons=all(k in text for k in PADDLE_KEYS))
    return dict(profile=True, buttons=None)


def _g7_found():
    """[(mode, pid)] of the G7s on USB, running or in their bootloader."""
    boot = [d for d in g7flash.usb_devices(g7flash.BOOT_VID, g7flash.BOOT_PID)
            if g7flash.product(d).lower() == g7flash.BOOT_NAME]
    return ([("running", g7flash.PID)] * len(g7flash.usb_devices(g7flash.VID, g7flash.PID))
            + [("bootloader", g7flash.BOOT_PID)] * len(boot))


def _detect_g7(out, mode):
    out.update(model=G7, mode=mode,
               pid=f"{g7flash.VID:04x}:{g7flash.PID:04x}" if mode == "running"
               else f"{g7flash.BOOT_VID:04x}:{g7flash.BOOT_PID:04x}")
    if mode == "bootloader":
        out["hidraw"] = True  # the bootloader is reached through usbfs, not hidraw
        return out
    out["hidraw"] = g7flash.app_node() is not None
    out["patched"] = patched_buttons(g7flash.PID)
    out["inputplumber"] = inputplumber_profile(g7flash.PID)
    return out


def detect():
    """What is connected: model, running or in its bootloader, patched or not."""
    g7 = _g7_found()
    try:
        found = g9flash.interfaces()
    except OSError:
        found = []
    usb = [p for p in _usb_pids() if any(p in (m["app"], m["dfu"]) for m in g9flash.MODELS.values())]
    pids = sorted({d["pid"] for d in found} | set(usb))
    count = len(pids) + len(g7)
    out = dict(connected=count > 0, multiple=count > 1, model=None, mode=None, pid=None,
               patched=None, hidraw=False, inputplumber=None, flash_enabled=FLASH_ENABLED)
    if count != 1:
        return out
    if g7:
        return _detect_g7(out, g7[0][0])
    pid = pids[0]
    model = g9flash.model_of(pid)
    m = g9flash.MODELS[model]
    mode = "bootloader" if pid == m["dfu"] else "running"
    page = g9flash.PAGE_DFU if mode == "bootloader" else g9flash.PAGE_APP
    out.update(model=model, mode=mode, pid=f"{g9flash.VID:04x}:{pid:04x}",
               hidraw=any(d["pid"] == pid and d["page"] == page for d in found))
    if mode == "running":
        out["patched"] = patched_buttons(pid)
        out["inputplumber"] = inputplumber_profile(pid)
    return out


# ---- images ----

def _urlopen(url):
    # Decky's Python may not find the system certificates by itself.
    bundle = next((p for p in ("/etc/ssl/certs/ca-certificates.crt", "/etc/ssl/cert.pem")
                   if os.path.exists(p)), None)
    context = ssl.create_default_context(cafile=bundle) if bundle else ssl.create_default_context()
    return urllib.request.urlopen(url, timeout=60, context=context)


def official_zip(model, cache_dir, report):
    """Path of the official zip for the model, downloaded once into the cache and hash-checked."""
    g9fw.M = g9fw.MODELS[model]
    os.makedirs(cache_dir, exist_ok=True)
    path = os.path.join(cache_dir, g9fw.zip_name(g9fw.M["version"]))
    raw = _read(path, "rb")
    if raw is not None and hashlib.sha256(raw).hexdigest() == g9fw.M["zip_sha256"]:
        return path
    report("downloading", "Downloading the official firmware from Lenovo")
    try:
        data = _urlopen(g9fw.stock_url()).read()
    except OSError as e:
        raise FirmwareError(f"download failed: {e}") from None
    if hashlib.sha256(data).hexdigest() != g9fw.M["zip_sha256"]:
        raise FirmwareError("the downloaded firmware is not the official one (hash mismatch): not used")
    with open(path + ".tmp", "wb") as f:
        f.write(data)
    os.replace(path + ".tmp", path)
    return path


def g7_official_zip(cache_dir, report):
    os.makedirs(cache_dir, exist_ok=True)
    path = os.path.join(cache_dir, g7fw.zip_name(g7fw.STOCK_VERSION))
    raw = _read(path, "rb")
    if raw is not None and hashlib.sha256(raw).hexdigest() == g7fw.ZIP_SHA256:
        return path
    report("downloading", "Downloading the official firmware from Lenovo")
    try:
        data = _urlopen(g7fw.stock_url()).read()
    except OSError as e:
        raise FirmwareError(f"download failed: {e}") from None
    if hashlib.sha256(data).hexdigest() != g7fw.ZIP_SHA256:
        raise FirmwareError("the downloaded firmware is not the official one (hash mismatch): not used")
    with open(path + ".tmp", "wb") as f:
        f.write(data)
    os.replace(path + ".tmp", path)
    return path


def build_g7_image(target, cache_dir, report):
    """The G7's main MCU image (G6C_ISP.bin): official, or with patches/g7, hash-checked."""
    files = _guard(g7fw.read_stock, g7_official_zip(cache_dir, report))
    report("building", "Checking the firmware" if target == "stock" else "Applying the patches")
    image = files[g7fw.MAIN]
    if target == "patched":
        paths = [os.path.join(PLUGIN_ROOT, "patches", name, "edits.txt") for name in g7fw.PATCHES]
        image = _guard(g7fw.apply_edits, image, [e for p in paths for e in _guard(g7fw.read_edits, p)])[0]
    want = PATCHED_SHA256[G7] if target == "patched" else g7fw.SHA256[g7fw.MAIN]
    if hashlib.sha256(image).hexdigest() != want:
        raise FirmwareError(f"the {target} image does not have the expected hash: not flashed")
    problems = g7flash.image_problems(image)
    if problems:
        raise FirmwareError(f"the {target} image failed its checks: {'; '.join(problems)}")
    return image


def build_image(model, target, cache_dir, report):
    """ota.bin bytes for the model: the official image, or with the patches. Checked against the
    hash table, then by g9flash's own image checks (stock loader, stock header, right model)."""
    if model == G7:
        return build_g7_image(target, cache_dir, report)
    stock_zip = official_zip(model, cache_dir, report)
    report("building", "Checking the firmware" if target == "stock" else "Applying the patches")
    g9fw.M = g9fw.MODELS[model]
    ota = _guard(g9fw.read_stock, stock_zip)
    if target == "patched":
        paths = [os.path.join(PLUGIN_ROOT, "patches", name, "edits.txt") for name in g9fw.M["patches"]]
        edits = [e for p in paths for e in _guard(g9fw.read_edits, p)]
        ota = _guard(g9fw.apply_edits, ota, edits)[0]
        want = PATCHED_SHA256[model]
    else:
        want = g9fw.M["ota_sha256"]
    if hashlib.sha256(ota).hexdigest() != want:
        raise FirmwareError(f"the {target} image does not have the expected hash: not flashed")
    path = os.path.join(cache_dir, f"ota-{model}-{target}.bin")
    with open(path, "wb") as f:
        f.write(ota)
    image, image_model = _guard(g9flash.read_image, path)
    if image_model != model:
        raise FirmwareError(f"the image is for the G9 {image_model}, not the G9 {model}")
    return image


# ---- the update ----

class Updater:
    """One firmware job at a time, in a thread; its state is polled by the tab."""

    def __init__(self, cache_dir, settings_path, log):
        self.cache_dir, self.settings_path, self.log = cache_dir, settings_path, log
        self.lock = threading.Lock()
        self.state = dict(active=False, phase="idle", progress=0.0, message="", error=None,
                          model=None, target=None, simulated=False, blocks=None)

    @property
    def active(self):
        return self.state["active"]

    def last_attempt(self):
        """Model and target of an update that did not finish (to offer it again)."""
        try:
            return json.loads(_read(self.settings_path) or "null")
        except ValueError:
            return None

    def _remember(self, attempt):
        if attempt is None:
            try:
                os.remove(self.settings_path)
            except FileNotFoundError:
                pass
            return
        os.makedirs(os.path.dirname(self.settings_path), exist_ok=True)
        with open(self.settings_path, "w") as f:
            json.dump(attempt, f)

    def _report(self, phase, message, progress=None):
        self.state.update(phase=phase, message=message)
        if progress is not None:
            self.state["progress"] = progress
        self.log(f"G9 firmware: {phase}: {message}")

    def start(self, model, target, before, after):
        """Start the job. before() pauses the plugin's own writes to the pad, after() resumes them."""
        if target not in TARGETS:
            raise FirmwareError("unknown firmware")
        if model not in MODELS:
            raise FirmwareError("unknown model")
        with self.lock:
            if self.active:
                raise FirmwareError("an update is already running")
            self.state.update(active=True, phase="starting", progress=0.0, message="", error=None,
                              model=model, target=target, simulated=not FLASH_ENABLED, blocks=None)
        threading.Thread(target=self._run, args=(model, target, before, after), daemon=True).start()

    def _run(self, model, target, before, after):
        paused = False
        try:
            image = build_image(model, target, self.cache_dir, self._report)
            before()
            paused = True
            if model == G7:
                self._flash_g7(target, image) if FLASH_ENABLED else self._simulate_g7(target, image)
            elif FLASH_ENABLED:
                self._flash(model, target, image)
            else:
                self._simulate(model, target, image)
            self._report("done", "The controller already had this firmware" if self.state["blocks"] == 0
                         else "Firmware installed", 1.0)
        except (FirmwareError, IOError) as e:
            self.state["error"] = str(e)
            self._report("failed", str(e))
        except Exception as e:  # never leave the tab waiting
            self.state["error"] = f"unexpected error: {e}"
            self._report("failed", self.state["error"])
        finally:
            if paused:
                try:
                    after()
                except Exception as e:
                    self.log(f"G9 firmware: resuming the plugin: {e}")
            self.state["active"] = False

    def _progress(self, fraction):
        self.state["progress"] = fraction

    def _confirm(self, plan):
        self.state["blocks"] = plan["differ"]
        self._report("flashing", f"Writing {plan['differ']} of {plan['blocks']} blocks")
        return True  # the user confirmed in the tab before the job started

    def _flash(self, model, target, image):
        found = _guard(g9flash.find, "dfu", g9flash.PAGE_DFU)
        if found is None:
            self._report("switching", "Restarting the controller into its bootloader")
            found = _guard(g9flash.find, "app", g9flash.PAGE_APP)
            if found is None:
                raise FirmwareError("no G9 found in Android mode (blue light)")
            if g9flash.model_of(found["pid"]) != model:
                raise FirmwareError(f"the controller is a G9 {g9flash.model_of(found['pid'])}")
            self._remember(dict(model=model, target=target))
            found = _guard(g9flash.switch)
        if g9flash.model_of(found["pid"]) != model:
            raise FirmwareError(f"the controller is a G9 {g9flash.model_of(found['pid'])}, "
                                f"the image is for the G9 {model}: refusing")
        self._remember(dict(model=model, target=target))
        self._report("checking", "Comparing the controller's firmware with the image")
        dev = g9flash.Device(found)
        try:
            g9flash.Bootloader(dev, log=lambda m: self.log(f"G9 bootloader: {m}")).update(
                image, self._confirm, self._progress)
        finally:
            dev.close()
        if self.state["blocks"] is None:
            self.state["blocks"] = 0  # already the same image: the flasher wrote nothing
        self._remember(None)
        self._report("restarting", "Waiting for the controller to start again")
        if not g9flash.wait("app", g9flash.PAGE_APP, 15):
            raise FirmwareError("the firmware is written, but the controller did not come back within "
                                "15 s: unplug it and plug it in again")

    def _g7_progress(self, fraction):
        if self.state["phase"] != "flashing":
            self._report("flashing", "Writing the firmware")
        self._progress(fraction)

    def _flash_g7(self, target, image):
        """As `g7flash.py flash --switch`: left chip check, settings saved, bootloader, settings back."""
        saved, patched_now = None, False
        if g7flash.usb_devices(g7flash.VID, g7flash.PID):
            v = g7flash.pad_versions()
            if not v or v["left"] != g7flash.LEFT_OK:
                raise FirmwareError(f"the G7's left chip must be {g7flash.LEFT_OK} (it is "
                                    f"{v['left'] if v else 'unknown'}): update it with the Legion app first")
            patched_now = v["main"] == g7flash.PATCHED
            node = g7flash.app_node()
            if node:
                dev = g7flash.Hidraw(node)
                try:
                    saved = g7flash.Gcm(dev, leds=patched_now).read()
                    self.log(f"G7 settings saved: {g7flash.describe(saved)}")
                except IOError as e:
                    self.log(f"G7 settings could not be read ({e}): checked after the flash")
                finally:
                    dev.close()
            self._remember(dict(model=G7, target=target, settings=saved))
            self._report("switching", "Restarting the controller into its bootloader")
            _guard(g7flash.switch)
        else:
            saved = (self.last_attempt() or {}).get("settings")
            if saved:  # JSON keys are strings
                saved = {k: ({int(a): (tuple(b) if isinstance(b, list) else b) for a, b in v.items()}
                             if isinstance(v, dict) else tuple(v) if isinstance(v, list) else v)
                         for k, v in saved.items()}
        saved = self._g7_leds(saved, target)
        dev = _guard(g7flash.open_bootloader)
        if dev is None:
            raise FirmwareError("the G7 did not show up in its bootloader")
        self._remember(dict(model=G7, target=target, settings=saved))
        self._report("checking", "Talking to the bootloader")
        try:
            g7flash.Bootloader(dev, log=lambda m: self.log(f"G7 bootloader: {m}")).update(
                image, lambda: True, self._g7_progress)
        finally:
            dev.close()
        self.state["blocks"] = 1
        self._report("restarting", "Waiting for the controller to start again")
        if not g7flash.wait_for(g7flash.VID, g7flash.PID, 15):
            raise FirmwareError("the firmware is written, but the controller did not come back within 15 s: "
                                "unplug it and plug it in again")
        self._remember(None)
        time.sleep(1.0)
        self._report("settings", "Putting the controller settings back")
        node = g7flash.app_node()
        if not node:
            raise FirmwareError("the firmware is written, but the controller's settings interface did not "
                                "come back: check the dead zones and paddles in the General tab")
        dev = g7flash.Hidraw(node)
        try:
            done = g7flash.restore(g7flash.Gcm(dev, leds=target == "patched"), saved)
        except IOError as e:
            raise FirmwareError(f"the firmware is written, but the settings could not be put back ({e}): "
                                "Factory Defaults in the General tab resets them") from None
        finally:
            dev.close()
        if done:
            self.log(f"G7 settings after the flash: {g7flash.describe(done)}")

    def _g7_leds(self, saved, target):
        """The stock firmware has no LED colours: they are kept in a file of ours from the last patched
        read, and go back with the next patched install."""
        path = os.path.join(os.path.dirname(self.settings_path), "g7_leds.json")
        if saved and saved.get("leds"):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                json.dump({str(k): v for k, v in saved["leds"].items()}, f)
        elif saved is not None and target == "patched":
            try:
                saved = dict(saved, leds={int(k): int(v) for k, v in json.loads(_read(path) or "{}").items()})
            except (ValueError, TypeError, AttributeError):
                pass
        return saved

    def _simulate_g7(self, target, image):
        other = build_g7_image("stock" if target == "patched" else "patched", self.cache_dir, lambda *a: None)
        self._report("switching", "Test mode: simulating the restart into the bootloader")
        time.sleep(2)
        check, _ = g7flash.power_cut_check(image)
        sim = g7flash.Simulator(other, check)

        def progress(fraction):
            self._g7_progress(fraction)
            time.sleep(0.02)

        g7flash.Bootloader(sim, log=lambda m: self.log(f"G7 simulated bootloader: {m}")).update(
            image, lambda: True, progress)
        if bytes(sim.flash[:len(image)]) != image:
            raise FirmwareError("simulation: the image was not written as expected")
        self.state["blocks"] = 1

    def _simulate(self, model, target, image):
        """Test mode: the same Bootloader code against g9flash's simulator, from the other image."""
        other = build_image(model, "stock" if target == "patched" else "patched", self.cache_dir,
                            lambda *a: None)
        self._report("switching", "Test mode: simulating the restart into the bootloader")
        time.sleep(2)
        check, _ = g9flash.power_cut_check(other, image)
        sim = g9flash.Simulator(other, check=check)

        def progress(fraction):
            self._progress(fraction)
            time.sleep(0.15)  # as slow as a real flash, so the screen can be tried

        g9flash.Bootloader(sim, log=lambda m: self.log(f"G9 simulated bootloader: {m}")).update(
            image, self._confirm, progress)
        if bytes(sim.flash[:len(image)]) != image or not sim.left:
            raise FirmwareError("simulation: the image was not written as expected")
        self._report("restarting", "Test mode: simulating the restart")
        time.sleep(2)
