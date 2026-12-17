# UltraDeck G9

![UltraDeck G9: Ambilight, Buttons and General tabs](docs/images/banner.png)

[![Discord: Armada LegionTab3](https://img.shields.io/badge/Discord-Armada%20LegionTab3-5865F2?style=for-the-badge&logo=discord&logoColor=white)](https://discord.gg/vdGuWa6sUK)

A [Decky](https://github.com/SteamDeckHomebrew/decky-loader) plugin for the **Lenovo Legion G9**
controller on Legion tablets running Armada with Steam's Game Mode (see [Systems](#systems)). From
the Quick Access menu, without leaving Game Mode, it does what Ultra Control (Legion app) does on
Android: lights, triggers, sticks, buttons, back paddles and their macros, vibration. It also does
what the app can't: Ambilight, and installing the **patched controller firmware**, with which the
back paddles and M become buttons of their own and each grip LED gets its own color. Back to the
stock firmware is one button away.

Tested on a G9 2025. On a G9 2026 neither the settings nor the firmware install have been tried
yet.

## What it does

Five tabs, switched with LB/RB:

- **Lights**: Ambilight, Static, Breathing, Rainbow or Off. Color, saturation and brightness are
  picked on bars that show the colors themselves; Breathing and Rainbow also have a speed. The
  Legion button follows the grips, has a color of its own, or is off.
  - **Ambilight**: the grips follow the edges of the game picture, with vividness, smoothing and
    updates per second, and a color of their own when the screen is not being captured. With the
    patched firmware, every grip LED follows its own piece of the edge.
- **Triggers**: Quick Trigger and dead zones for LT and RT.
- **Sticks**: inner and outer dead zone for each stick.
- **Buttons**: what each back paddle (L4, R4, L5, R5) does, macros included, then D-pad diagonal
  lock, left stick and D-pad swap, A↔B and X↔Y swap, and the Legion and M swap (patched firmware).
- **General**: grip vibration (the controller buzzes briefly at the new level), the controller's
  firmware version, factory defaults (vibration, triggers, sticks and buttons; lights and back
  paddles are not touched), and the firmware install.

The controller stores its settings itself, so they stay when the plugin is gone. Only Ambilight
needs the plugin running.

## Controllers

| Model   | USB ID      | Settings | Firmware install                          |
|---------|-------------|----------|-------------------------------------------|
| G9 2025 | `3537:1134` | tested   | tested, stock ↔ patched                   |
| G9 2026 | `3537:1136` | untested | experimental, never tried on a controller |
| G7      | `3537:1129` | untested | stock ↔ patched; the flasher is tested on a G7, the plugin not yet |

The G7 has fewer settings than the G9, as in the Legion app: dead zones, quick trigger, d-pad
options, A↔B/X↔Y swap and the two paddles L4/R4. It has no vibration level or macros, and the
plugin shows only what it has. It also has:

- **How to Calibrate Sticks and Triggers** (Sticks tab): the steps of the calibration on the
  controller (Start + Select + Home). It can't be started from the plugin: that hangs the G7;
- with the patched firmware (130.50), a color for the Legion and M LEDs (Lights tab).

The G9 must be in Android mode (blue light). From Xbox or DS5 mode, hold View + Menu for
2 seconds.

## Systems

Made on my [Armada port for the Legion Tab Gen 3](https://github.com/enij90/armada-tb321fu), the
only system where it is tested. It needs Steam's Game Mode with Decky Loader and the controller on
USB, so it should also run on ArmadaOS Freedom. Linux distributions without Game Mode can't use it.

| Tablet                                  | System                                                                    |
|-----------------------------------------|---------------------------------------------------------------------------|
| Legion Tab Gen 3 / Y700 Gen 3 (TB321FU) | [Armada for the Gen 3](https://github.com/enij90/armada-tb321fu) (tested) |
| Legion Y700 Gen 4 (TB322FC)             | [ArmadaOS Freedom](https://github.com/ArmadaOS-Freedom/armadaos-freedom)  |
| Legion Tab Gen 5 / Y700 Gen 5 (TB323FU) | [ArmadaOS Freedom](https://github.com/ArmadaOS-Freedom/armadaos-freedom)  |

On ArmadaOS Freedom, for now, with the patched firmware L5, R5 and M do not reach Steam and Swap
Legion and M does not work: Freedom's InputPlumber maps for the G9 do not include those buttons yet. The
settings and the stock firmware are not affected.

## Stock or patched firmware

The patched firmware is from [legion-g9-firmware](https://github.com/enij90/legion-g9-firmware),
where the patches are documented. It makes the back paddles and M buttons of their own and drives
each grip LED separately. The plugin recognises which firmware the controller runs (by the buttons it
reports, since the version number stays the same) and shows only the options that work with it:

| | Stock | Patched |
|---|---|---|
| Ambilight | one color per grip | one color per LED (**One Color per LED** toggle) |
| Swap Legion and M | hidden (shown only to turn it off) | Legion opens the Quick Access menu, M is the Steam button |
| Back paddles | copy another button, set in the plugin | buttons of their own, set in Steam's controller settings |
| Macros on the back paddles | recorded on the controller, shown and edited in the plugin | not edited in the plugin |
| M shortcuts of the firmware (lights, vibration, turbo) | still active | removed |

## Macros on the back paddles

With the stock firmware a back paddle can play a macro: a sequence of up to 12 button presses.
Macros are recorded on the controller and shown in the plugin, in **Buttons → paddle → Macro…**:

- each step with its button, how long it is held and the pause before it; **✕** removes a step;
- **Hold**: the macro plays only while the paddle is held; **Loop**: it repeats;
- **Record** shows how to record one on the controller: M + the paddle, the buttons, then the paddle
  again to stop. Past 12 steps the controller vibrates and stops recording. Every small stick
  movement counts as a step, so a stick rotation fills the macro;
- **Delete** removes the macro and the paddle goes back to its own button.

The controller sends a macro in packets of 11 steps; the plugin reads and writes them in packets too,
as the Legion app does.

## Installing the firmware

> [!WARNING]
> **Flashing firmware is risky and you do it at your own risk.** The patched firmware is unofficial
> and not made or supported by Lenovo. Installing any firmware, patched or stock, can leave the
> controller unusable, and it may void your warranty. I take no responsibility for damaged
> controllers or any other consequence of using this plugin.

In **General → Firmware**, the plugin shows the model and which firmware it runs, with **Install
Patched Firmware** or **Back to Stock Firmware**. Lenovo's firmware is not included in the plugin:

1. The official firmware is downloaded from Lenovo's update server and its checksum is checked.
2. For the patched firmware, the patches are applied and the result is checked against the known
   checksum of the patched image.
3. After a confirmation, the controller restarts into its bootloader and only the blocks that change
   are rewritten, with the progress on screen.

During the update the lights and all controller settings are paused, and the controller disappears
for a few tens of seconds: use the touch screen, and do not unplug the controller or turn off the
tablet. If an update is interrupted, the controller stays in its bootloader: the plugin finds it there
and offers to resume. If the controller no longer starts at all, neither this plugin nor the Legion
app can recover it. That needs the chip's download mode (MaskROM) and extra hardware.

On the G7 only the main chip is rewritten (130.09 ↔ 130.50, the left chip must be 2.1: otherwise
update it with the Legion app first). Every flash, also the Legion app's, wipes the G7's dead zones,
trigger ranges, Quick Trigger, paddles and LED colors. The plugin reads them before and writes them
back after; a field that was already wiped gets its factory value. The stock firmware has no LED colors, so the plugin keeps them and puts them back with the next patched install. With the patched firmware L4, R4,
M and Screenshot become buttons of their own (`BTN_TRIGGER_HAPPY1`–`4`), which need an InputPlumber
profile for the G7 to reach Steam.

With a G9 2026 connected, the Firmware section marks the install as experimental and shows an **I
Understand the Risk** toggle: the install button stays disabled until it is on.

Patched images built before December 2026 restart the controller as soon as Breathing is chosen.
To get a current one, go back to stock firmware and install the patched one again.

## Requirements

- Decky Loader on a system where the G9 shows up as `/dev/hidraw*`. The plugin runs as root to reach
  it, over the controller's vendor HID interface (usage page `0xFF7A`).
- **Swap Legion and M** and the patched paddles: InputPlumber with the G9 capability map
  (`lenovo_legion_g9`) with entries for L5, R5 and M, as in Armada (not yet on Freedom, see
  [Systems](#systems)). For the swap, the plugin writes a copy of that map with the two buttons
  swapped to `/etc/inputplumber/capability_maps.d/` and restarts InputPlumber; turning the swap off
  deletes it. The Firmware section warns when InputPlumber has no profile for the controller, or when
  its map has no entries for the paddles and M.
- **Firmware install**: internet access, to download the official firmware.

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
  The Armada OS fork by [jl-casella](https://github.com/jl-casella/decky-colores) is where it ran on the
  G9 first.
- [g9-control-center](https://github.com/JRobertoMA/g9-control-center) by JRobertoMA: its
  documentation (settings, paddle mappings) was the reference for the packet formats, checked on the
  2025 controller against the official Legion app.
- [mizasquare/legion-g9_2026-firmware](https://github.com/mizasquare/legion-g9_2026-firmware): the
  documentation of the bootloader's USB update protocol the firmware install is built on, the M gate
  (the fix that lets M through as you press it), and the G9 2026 patch sites the 2026 firmware here
  starts from.
- [dank0i/cyclone2](https://github.com/dank0i/cyclone2): reverse engineering of a twin GameSir
  controller, a map of this firmware family.

GPL-3.0-or-later, provided as is, without any warranty. Lenovo, Legion and GameSir are trademarks of their owners. Not affiliated with them.
