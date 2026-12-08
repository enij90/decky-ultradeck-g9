# UltraDeck G9

[![Discord: Armada LegionTab3](https://img.shields.io/badge/Discord-Armada%20LegionTab3-5865F2?style=for-the-badge&logo=discord&logoColor=white)](https://discord.gg/vdGuWa6sUK)

A [Decky](https://github.com/SteamDeckHomebrew/decky-loader) plugin for the **Lenovo Legion G9**
controller (2025, USB `3537:1134`): its lights, triggers, sticks, buttons, back paddles and vibration
from the Quick Access menu, with no need for the Legion app or for the controller's own M shortcuts.

Made for my [Armada port for the Legion Tab Gen 3](https://github.com/enij90/armada-tb321fu).
**Experimental**: so far tested only on my own controller.

Five tabs, switched with LB/RB: **Lights**, **Triggers**, **Sticks**, **Buttons** and **General**.
The controller stores every setting itself, so they stay when the plugin is gone (the Ambilight needs
the plugin running). The plugin talks to it over its vendor HID interface (usage page `0xFF7A`); the
controller must be in Android mode (blue light).

## With the stock firmware

Everything here works with the controller's own firmware, as Lenovo ships it:

- **Lights**: Static, Breathing, Rainbow or off, with color, brightness and speed. The lights come
  back after sleep and when the controller reconnects.
- **Ambilight**: the grips follow the edges of the game picture, one color per grip.
- **Legion button light**: the same as the grips, a color of its own, or off, in every light mode.
- **Triggers**: quick trigger for LT and RT, and the start and end of each trigger's travel on one bar
  with two handles.
- **Sticks**: inner dead zone and outer zone of each stick, also on one bar with two handles.
- **Buttons**: d-pad diagonal lock, left stick ↔ d-pad swap, A↔B and X↔Y swap, and which button
  each back paddle (L4, R4, L5, R5) copies, as in the Legion app. With the patched firmware the
  paddles are buttons of their own: set them in Steam's controller settings and leave them on Nothing
  here, or a paddle sends both.
- **General**: grip vibration (the controller buzzes briefly at the new level; the tablet's own motors
  stay still), the firmware version and factory defaults. Factory defaults leave the lights and the
  paddles alone.

## With the patched firmware

These need the patched firmware from
[legion-g9-firmware](https://github.com/enij90/legion-g9-firmware):

- **Ambilight, one color per LED** (per-LED patch): every grip LED follows its own piece of the
  screen edge, and the Legion button follows the LED next to it (or keeps its own color). With any
  other firmware leave "One color per LED" off, or the grips jump between colors.
- **Swap Legion and M** (buttons patch, in Buttons): Legion opens the Quick Access menu and M is the
  Steam button. The stock firmware does not report M at all.
- **Back paddles as buttons of their own** (buttons patch): L4, R4, L5 and R5 reach Steam as separate
  buttons, so they are set in Steam's controller settings. Leave them on Nothing in the plugin's
  Buttons tab: a paddle set there also sends the button it copies.
- **No firmware shortcuts in the way** (buttons patch): with the stock firmware the controller's own
  M shortcuts (stick as a mouse, light and vibration changes, turbo) still run next to the plugin;
  the patch takes them out, so the plugin is the only place these settings change.

Patched images built before December 2026 restart the controller as soon as Breathing is chosen:
flash a current one.

## Requirements

- Decky Loader on a system where the G9 shows up as `/dev/hidraw*`. The plugin runs as root to reach
  it.
- **Swap Legion and M**: InputPlumber with the G9 capability map (`lenovo_legion_g9`), as in Armada.
  The plugin writes a copy of that map with the two buttons swapped to
  `/etc/inputplumber/capability_maps.d/` and restarts InputPlumber; turning the swap off deletes it.

## Install

1. Download `ultradeck-g9-<version>.zip` from the
   [latest release](https://github.com/enij90/decky-ultradeck-g9/releases/latest).
2. In Decky's settings turn on **Developer mode**, then in the **Developer** tab choose **Install
   Plugin from ZIP File** and pick the zip.

To update, install the new zip the same way.

## Build

```sh
corepack pnpm install
corepack pnpm run build
python3 tools/package.py    # writes ultradeck-g9-<version>.zip
```

## Credits

- [Colores](https://github.com/Hooandee/decky-colores) by Hooandee and contributors (GPL-3.0): the
  Ambilight screen sampling, `py_modules/pw_capture.py` and the G9 light packets are adapted from it.
- The G9 settings protocol was mapped with the official Legion app; the documentation of
  [g9-control-center](https://github.com/JRobertoMA/g9-control-center) by JRobertoMA (settings,
  paddle mappings) was the reference for the packet formats, checked on the 2025 controller. The
  per-LED command is the one from
  [legion-g9-firmware](https://github.com/enij90/legion-g9-firmware/blob/main/docs/perled.md).

GPL-3.0-or-later. Lenovo, Legion and GameSir are trademarks of their owners. Not affiliated with them.
