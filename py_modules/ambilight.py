"""Ambilight for the Legion G9 grips: sample the screen edges next to each grip and light the LEDs.

Adapted from Colores (py_modules/ambilight.py), Copyright (C) 2026 Hooandee and contributors,
GPL-3.0-or-later. Changes: only the host-Python PipeWire capture (pw_capture.py) is kept, the
GStreamer backends and the generic zone layouts are gone, and the layout is the G9's: five LEDs down
each grip, each one following its own band of the lower half of the screen edge next to it.
"""

import asyncio
import colorsys
import json
import logging
import os
from pathlib import Path

logger = logging.getLogger("g9.ambilight")

GAMESCOPE_NODE = "gamescope"
CAP_W = 64
CAP_H = 36
RETRY_INTERVAL = 3.0
MAX_RETRY_INTERVAL = 30.0
STABLE_CAPTURE_INTERVAL = 15.0
# gamescope has one PipeWire stream and sizes it for its readers: while our small capture is
# linked, another reader (Steam Remote Play) would get tiny frames. Step aside while anyone else
# reads it and come back SHARED_RESUME_DELAY seconds after the last one leaves.
OWN_NODE_NAME = "g9-ambilight"
SHARED_CHECK_INTERVAL = 1.0
SHARED_RESUME_DELAY = 2.0
RELEASE_TIMEOUT = 2.0  # pw_capture.py hands the stream back at full size on SIGTERM

PW_CAPTURE = Path(__file__).resolve().parent / "pw_capture.py"
_PIPEWIRE_LIBS = ("lib64/libpipewire-0.3.so.0", "lib/libpipewire-0.3.so.0",
                  "lib/aarch64-linux-gnu/libpipewire-0.3.so.0")
_NATIVE_ENV_KEYS = ("LD_LIBRARY_PATH", "LD_PRELOAD", "PYTHONHOME", "PYTHONPATH")

# The grip LEDs sit on the lower half of the tablet's sides: sample a narrow band of the lower half
# of each screen edge, weighted towards the edge (checked on the TB321FU with the G9).
EDGE_TOP = 0.45
EDGE_WIDTH = 0.10
EDGE_FALLOFF = 1.5
MIN_SHARE = 0.05
LEDS_PER_SIDE = 5
LAYOUT = [
    ([0.0, EDGE_TOP, EDGE_WIDTH, 1.0], list(range(0, LEDS_PER_SIDE))),
    ([1.0 - EDGE_WIDTH, EDGE_TOP, 1.0, 1.0], list(range(LEDS_PER_SIDE, 2 * LEDS_PER_SIDE))),
]
ZONES = 2 * LEDS_PER_SIDE


def _native_bin(name):
    host_bin = Path("/run/host/usr/bin")
    if host_bin.is_dir():
        path = host_bin / name
        return str(path) if path.is_file() and os.access(path, os.X_OK) else None
    path = Path("/usr/bin") / name
    return str(path) if path.is_file() and os.access(path, os.X_OK) else None


def _native_env(runtime_dir):
    env = dict(os.environ)
    for key in _NATIVE_ENV_KEYS:
        env.pop(key, None)
    if runtime_dir:
        env["XDG_RUNTIME_DIR"] = runtime_dir
    return env


def capture_tools():
    """(python, pw-dump) on the host, or None when the capture cannot run."""
    python = _native_bin("python3")
    pw_dump = _native_bin("pw-dump")
    if not python or not pw_dump or not PW_CAPTURE.is_file():
        return None
    usr = Path(python).parent.parent
    if not any((usr / lib).exists() for lib in _PIPEWIRE_LIBS):
        return None
    return python, pw_dump


def subdivide_rows(region, count):
    x0, y0, x1, y1 = region
    height = (y1 - y0) / count
    return [(x0, y0 + i * height, x1, y0 + (i + 1) * height) for i in range(count)]


def avg_region(frame, width, height, region):
    x0, y0, x1, y1 = region
    cx0 = max(0, int(x0 * width))
    cx1 = min(width, max(cx0 + 1, int(x1 * width)))
    cy0 = max(0, int(y0 * height))
    cy1 = min(height, max(cy0 + 1, int(y1 * height)))
    r = g = b = n = 0
    for y in range(cy0, cy1):
        base = y * width * 3
        for x in range(cx0, cx1):
            i = base + x * 3
            r += frame[i]
            g += frame[i + 1]
            b += frame[i + 2]
            n += 1
    return (r // n, g // n, b // n) if n else (0, 0, 0)


def dominant_region(frame, width, height, region, falloff=0.0, min_share=MIN_SHARE):
    """Pick the prevalent visible hue instead of washing mixed colors to grey."""
    x0, y0, x1, y1 = region
    cx0 = max(0, int(x0 * width))
    cx1 = min(width, max(cx0 + 1, int(x1 * width)))
    cy0 = max(0, int(y0 * height))
    cy1 = min(height, max(cy0 + 1, int(y1 * height)))
    from_left = x0 <= 0.0
    span = max(1, cx1 - cx0)
    buckets = [[] for _ in range(12)]
    total_weight = 0.0
    for x in range(cx0, cx1):
        distance = ((x - cx0) if from_left else (cx1 - 1 - x)) / span
        weight = (1.0 - distance) ** falloff if falloff > 0 else 1.0
        for y in range(cy0, cy1):
            total_weight += weight
            i = (y * width + x) * 3
            color = (frame[i], frame[i + 1], frame[i + 2])
            highest = max(color)
            chroma = highest - min(color)
            if highest < 24 or chroma < 32:
                continue
            hue, _, _ = colorsys.rgb_to_hsv(*(c / 255 for c in color))
            buckets[min(11, int(hue * 12))].append((color, chroma * weight, weight))
    winner = max(buckets, key=lambda bucket: sum(w for _, _, w in bucket))
    winner_weight = sum(w for _, _, w in winner)
    if len(winner) < 3 or winner_weight < total_weight * min_share:
        return avg_region(frame, width, height, region)
    weight = sum(chroma for _, chroma, _ in winner)
    return tuple(round(sum(color[ch] * chroma for color, chroma, _ in winner) / weight) for ch in range(3))


def boost_saturation(color, factor):
    r, g, b = color
    gray = r * 0.299 + g * 0.587 + b * 0.114
    return tuple(int(max(0, min(255, gray + (c - gray) * factor))) for c in (r, g, b))


def lerp(current, target, alpha):
    return tuple(int(c + (t - c) * alpha) for c, t in zip(current, target))


def alpha_for(smoothing):
    return max(0.04, 1.0 - max(0, min(100, smoothing)) / 100.0)


def adaptive_alpha(current, target, base_alpha):
    delta = max(abs(current[i] - target[i]) for i in range(3))
    return max(base_alpha, min(1.0, delta / 128.0))


def _replace_with_latest(queue, item):
    if queue.full():
        queue.get_nowait()
    queue.put_nowait(item)


async def _read_latest_frames(reader, frame_bytes, queue):
    try:
        while True:
            _replace_with_latest(queue, await reader.readexactly(frame_bytes))
    except Exception as error:  # noqa: BLE001
        _replace_with_latest(queue, error)


class SourceConsumers:
    """Who reads which PipeWire node, kept up to date from `pw-dump --monitor`."""

    def __init__(self):
        self.links = {}
        self.nodes = {}
        self.clients = {}

    def update(self, objects):
        for obj in objects:
            oid = obj.get("id")
            info = obj.get("info")
            if info is None:
                for table in (self.links, self.nodes, self.clients):
                    table.pop(oid, None)
                continue
            kind = obj.get("type") or ""
            props = info.get("props")
            if kind.endswith(":Link"):
                self.links[oid] = (info.get("output-node-id"), info.get("input-node-id"))
            elif kind.endswith(":Node") and props is not None:
                self.nodes[oid] = (props.get("node.name"), props.get("client.id"))
            elif kind.endswith(":Client") and props is not None:
                self.clients[oid] = props.get("application.process.id")

    def _is_own(self, node, own_pid):
        name, client = self.nodes.get(node, (None, None))
        if name == OWN_NODE_NAME:
            return True
        pid = self.clients.get(client)
        return own_pid is not None and pid is not None and int(pid) == own_pid

    def others(self, source, own_pid=None):
        return sorted({dst for src, dst in self.links.values()
                       if src == source and not self._is_own(dst, own_pid)})


def _decode_json_stream(buf, decoder, on_value):
    while True:
        rest = buf.lstrip()
        if not rest:
            return ""
        try:
            value, end = decoder.raw_decode(rest)
        except ValueError:
            return rest
        on_value(value)
        buf = rest[end:]


class Ambilight:
    """apply(colors) gets ZONES RGB tuples: left grip top-down, then right grip top-down."""

    def __init__(self, apply, runtime_dir, uid=None, gid=None):
        self._apply = apply
        self._runtime_dir = runtime_dir
        self._cred = {"user": uid, "group": gid} if uid is not None else {}
        self._task = None
        self._proc = None
        self._watch_task = None
        self._consumers = SourceConsumers()
        self._options = {}
        self._node_serial = None
        self.status = "idle"
        self._current = [(0, 0, 0)] * ZONES
        self._targets = [(0, 0, 0)] * ZONES
        self._tools = capture_tools()

    @property
    def running(self):
        return self._task is not None and not self._task.done()

    def set_options(self, options):
        self._options = dict(options or {})

    def start(self, options):
        self.set_options(options)
        if self.running:
            return
        logger.info("ambilight starting")
        self._task = asyncio.get_event_loop().create_task(self._run())

    async def stop(self):
        task, proc, watch = self._task, self._proc, self._watch_task
        self._task = self._watch_task = None
        for t in (task, watch):
            if t is not None:
                t.cancel()
        self._kill()
        pending = [t for t in (task, watch) if t is not None]
        if proc is not None:
            pending.append(proc.wait())
        await asyncio.gather(*pending, return_exceptions=True)
        self.status = "idle"

    def _kill(self):
        if self._proc is not None:
            try:
                self._proc.kill()
            except ProcessLookupError:
                pass
            self._proc = None

    def _env(self):
        return _native_env(self._runtime_dir)

    def _fallback(self):
        return [tuple(self._options.get("fallback") or (0, 0, 0))] * ZONES

    def _interval(self):
        return 1.0 / max(1, min(60, int(self._options.get("fps", 10))))

    async def _find_node(self):
        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                self._tools[1], stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                env=self._env(), **self._cred)
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=5)
            data = json.loads(out)
        except (OSError, ValueError, asyncio.TimeoutError) as error:
            logger.warning("pw-dump failed: %s", error)
            if proc is not None and proc.returncode is None:
                proc.kill()
                await asyncio.gather(proc.wait(), return_exceptions=True)
            return None
        for obj in data:
            props = (obj.get("info") or {}).get("props") or {}
            if props.get("node.name") == GAMESCOPE_NODE and "Video" in str(props.get("media.class", "")):
                # WirePlumber resolves target.object by name or serial, never by id.
                self._node_serial = props.get("object.serial")
                return obj.get("id")
        return None

    async def _watch_consumers(self):
        while True:
            proc = None
            try:
                proc = await asyncio.create_subprocess_exec(
                    self._tools[1], "--monitor", "--no-colors", stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL, env=self._env(), **self._cred)
                decoder = json.JSONDecoder()
                buf = ""
                fresh = SourceConsumers()

                def on_value(value):
                    self._consumers = fresh
                    fresh.update(value if isinstance(value, list) else [value])

                while chunk := await proc.stdout.read(65536):
                    buf = _decode_json_stream(buf + chunk.decode(errors="replace"), decoder, on_value)
            except OSError as error:
                logger.warning("pw-dump monitor failed: %s", error)
            finally:
                if proc is not None and proc.returncode is None:
                    proc.kill()
                    await asyncio.gather(proc.wait(), return_exceptions=True)
            self._consumers = SourceConsumers()
            await asyncio.sleep(RETRY_INTERVAL)

    def _shared(self, node, proc=None):
        return self._consumers.others(node, proc.pid if proc is not None else None)

    async def _release(self, proc):
        if proc.returncode is not None:
            return
        try:
            proc.terminate()
            await asyncio.wait_for(proc.wait(), RELEASE_TIMEOUT)
        except ProcessLookupError:
            pass
        except asyncio.TimeoutError:
            logger.warning("ambilight capture did not release the stream in time")

    async def _wait_until_unshared(self, node):
        logger.info("ambilight paused: gamescope node %s also read by %s", node, self._shared(node))
        self.status = "shared"
        self._apply(self._fallback())
        loop = asyncio.get_running_loop()
        quiet_since = None
        while True:
            await asyncio.sleep(SHARED_CHECK_INTERVAL)
            if self._shared(node):
                quiet_since = None
            elif quiet_since is None:
                quiet_since = loop.time()
            elif loop.time() - quiet_since >= SHARED_RESUME_DELAY:
                return

    async def _run(self):
        frame_bytes = CAP_W * CAP_H * 3
        retry_delay = RETRY_INTERVAL
        while True:
            if self._tools is None:
                self._tools = capture_tools()
                if self._tools is None:
                    self.status = "unavailable"
                    self._apply(self._fallback())
                    await asyncio.sleep(RETRY_INTERVAL)
                    continue
            if self._watch_task is None:
                self._watch_task = asyncio.create_task(self._watch_consumers())
            node = await self._find_node()
            if node is None:
                self.status = "no_source"
                self._apply(self._fallback())
                await asyncio.sleep(RETRY_INTERVAL)
                continue
            if self._shared(node):
                await self._wait_until_unshared(node)
                continue

            command = [self._tools[0], "-I", str(PW_CAPTURE),
                       str(self._node_serial if self._node_serial is not None else node),
                       str(CAP_W), str(CAP_H), str(round(1.0 / self._interval()))]
            proc = reader = None
            shared = False
            logger.info("ambilight capture: node=%s fps=%.0f", node, 1.0 / self._interval())
            try:
                proc = await asyncio.create_subprocess_exec(
                    *command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                    env=self._env(), **self._cred)
                self._proc = proc
                self.status = "running"
                frames = asyncio.Queue(maxsize=1)
                reader = asyncio.create_task(_read_latest_frames(proc.stdout, frame_bytes, frames))
                started = asyncio.get_running_loop().time()
                while True:
                    try:
                        frame = await asyncio.wait_for(frames.get(), SHARED_CHECK_INTERVAL)
                    except asyncio.TimeoutError:
                        frame = None
                    if self._shared(node, proc):
                        shared = True
                        await self._release(proc)
                        break
                    if frame is None:
                        # A still screen sends no frames: keep fading towards the last targets.
                        self._tick()
                        continue
                    if isinstance(frame, Exception):
                        raise frame
                    if asyncio.get_running_loop().time() - started >= STABLE_CAPTURE_INTERVAL:
                        retry_delay = RETRY_INTERVAL
                    self._update_targets(frame)
                    self._tick()
                    await asyncio.sleep(self._interval())
            except asyncio.IncompleteReadError:
                self.status = "no_source"
                if proc is not None:
                    err = await proc.stderr.read()
                    logger.warning("ambilight stream ended (rc=%s): %s", proc.returncode,
                                   err.decode(errors="replace")[:300])
                self._apply(self._fallback())
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.exception("ambilight loop failed")
            finally:
                if reader is not None:
                    reader.cancel()
                    await asyncio.gather(reader, return_exceptions=True)
                if proc is not None and proc.returncode is None:
                    proc.kill()
                    await asyncio.gather(proc.wait(), return_exceptions=True)
                if self._proc is proc:
                    self._proc = None
            if shared:
                await self._wait_until_unshared(node)
                continue
            await asyncio.sleep(retry_delay)
            retry_delay = min(retry_delay * 2, MAX_RETRY_INTERVAL)

    def _update_targets(self, frame):
        sat = float(self._options.get("saturation", 1.4))
        for region, zones in LAYOUT:
            for band, zone in zip(subdivide_rows(region, len(zones)), zones):
                sampled = dominant_region(frame, CAP_W, CAP_H, band, falloff=EDGE_FALLOFF)
                self._targets[zone] = boost_saturation(sampled, sat)

    def _tick(self):
        base = alpha_for(self._options.get("smoothing", 75))
        self._current = [lerp(c, t, adaptive_alpha(c, t, base)) for c, t in zip(self._current, self._targets)]
        self._apply(list(self._current))
