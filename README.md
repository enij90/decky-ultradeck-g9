# UltraDeck G9

A [Decky](https://github.com/SteamDeckHomebrew/decky-loader) plugin for the **Lenovo Legion G9**
controller (2025, USB `3537:1134`): its settings and its lights from the Quick Access menu, with no
need for the Legion app or for the controller's own M shortcuts.

Made for my [Armada port for the Legion Tab Gen 3](https://github.com/enij90/armada-tb321fu) and
the patched G9 firmware from [legion-g9-firmware](https://github.com/enij90/legion-g9-firmware),
which takes the M shortcuts out. **Experimental**: so far tested only on my own controller.

## What it does

Four tabs, switched with LB/RB:

- **Lights**: Static, Breathing, Rainbow or off, with color, brightness and speed, and **Ambilight**:
  the grips follow the edges of the game picture, one color per LED with the per-LED firmware, one
  per grip without it. The lights come back after sleep and when the controller reconnects.
- **Triggers**: quick trigger for LT and RT, and the start and end of each trigger's travel on one bar
  with two handles.
- **Sticks**: inner dead zone and outer zone of each stick, also on one bar with two handles.
- **Pad**: grip vibration, d-pad diagonal lock, left stick ↔ d-pad swap, A↔B and X↔Y swap, the
  firmware version, factory defaults, and **Swap Legion and M** (Legion opens the Quick Access menu,
  M is the Steam button).

The controller stores every setting itself, so they stay when the plugin is gone. The plugin talks
to it over its vendor HID interface (usage page `0xFF7A`); the controller must be in Android mode
(blue light).

## Requirements

- Decky Loader on a system where the G9 shows up as `/dev/hidraw*`.
- **Ambilight**: gamescope's PipeWire screen capture and `python3` on the host.
- **One color per LED**: the per-LED patch from
  [legion-g9-firmware](https://github.com/enij90/legion-g9-firmware). With the stock firmware leave
  "One color per LED" off.
- **Breathing**: the stock firmware or a current patched image. Patched images built before
  December 2026 restart the controller in Breathing.
- **Swap Legion and M**: InputPlumber with the G9 capability map (`lenovo_legion_g9`), as in Armada.
  The plugin writes a copy of that map with the two buttons swapped to
  `/etc/inputplumber/capability_maps.d/` and restarts InputPlumber; turning the swap off deletes it.
  M needs the paddles patch of the firmware to be a button at all.

## Build and install

```sh
corepack pnpm install
corepack pnpm run build
```

Then zip `dist/`, `main.py`, `plugin.json`, `package.json`, `LICENSE` and `py_modules/` into a
`ultradeck-g9/` folder and install the zip in Decky (developer mode, install from file), or copy that
folder to `~/homebrew/plugins/` and restart Decky.

## Credits

- [Colores](https://github.com/Hooandee/decky-colores) by Hooandee and contributors (GPL-3.0): the
  Ambilight screen sampling, `py_modules/pw_capture.py` and the G9 light packets are adapted from it.
- The G9 settings protocol was mapped with the official Legion app and documented by the
  community; the per-LED command is the one from
  [legion-g9-firmware](https://github.com/enij90/legion-g9-firmware/blob/main/docs/perled.md).

GPL-3.0-or-later. Lenovo, Legion and GameSir are trademarks of their owners. Not affiliated with them.
