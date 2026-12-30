# Isobar micro

A 44 × 25 × 11 mm case for a **Seeed Studio XIAO ESP32-C6** and a **DFRobot Fermion BMP581** (SEN0667). The boards lie side by side and are joined by four short wires. No perfboard, no headers, no screws.

> **Status:** printed and built once, with the normal base. Everything fits with the wires soldered in, the lid snaps on and holds, and the logger runs at the sensor's full rate over WiFi. See [Not verified yet](#not-verified-yet) for what is still open.

![Closed case](images/01_closed.jpg)

| | Isobar micro | 5 × 7 cm case |
|---|---|---|
| Outer size | 43.6 × 25.2 × 10.6 mm | 76.4 × 56.4 × 28.4 mm |
| Outer volume | 12 cm³ | 122 cm³ |

![Size next to the 5 × 7 cm case](images/08_size.jpg)

## Parts

| Part | Quantity |
|---|---|
| Seeed Studio XIAO ESP32-C6, **bare, without pin headers** | 1 |
| DFRobot Fermion BMP581 (SEN0667), **bare, without pin headers** | 1 |
| Insulated wire, about 30 mm each. 22 AWG stranded silicone wire fits (used in the first build); thinner wire is easier to lay and conducts less heat. The figures show 30 AWG (0.8 mm over the insulation) | 4 |
| Lid `isobar_micro_lid.stl`, transparent neon green PETG | 1 |
| One base, Galaxy Black PETG: `isobar_micro_base.stl` (flat) or `isobar_micro_base_magnets.stl`. Both also exist as `..._strong.stl` with a tighter clip | 1 |
| Magnets 10 × 3 mm, only for the magnet base | 2 |

If headers are already soldered to a board, it does not fit: there are 2.2 mm under the boards.

## Printing

PETG, 0.4 mm nozzle, 0.2 mm layers (0.15 mm looks better on the lid), 3 perimeters, no supports. The files are already in print orientation: the lid lies face down. About 7 g with the flat base and 10 g with the magnet base, both at 100 % infill.

Print the base with a brim if it lifts: the four spring tongues are thin (1.05 mm). They bend across the layers, so print them hot enough for good layer adhesion and with little cooling.

## Wiring

![Wiring](images/04_wiring.jpg)

| XIAO | GPIO | BMP581 board |
|---|---|---|
| 3V3 | | 3V3 |
| GND | | GND |
| D4 | GPIO22 | SDA |
| D5 | GPIO23 | SCL |

The wires run **under** the boards. SDA and SCL cross once, so use insulated wire. Solder from below, trim the joints to 1.4 mm or less, and leave CSB, SDO and INT open.

**Firmware:** the logger firmware of this repository sends every sample (about 490 per second) to the viewer, over USB or WiFi:

```bash
cd firmware
pio run -e xiao_c6 -t upload
```

Then connect with the viewer and choose the WiFi network there ([details](../../README.md#wifi-xiao-esp32-c6)). In the first build it delivers 492 samples per second over WiFi, the sensor's full rate, without losing any.

For Home Assistant, use ESPHome instead:

```yaml
esp32:
  variant: esp32c6
  framework:
    type: esp-idf

i2c:
  sda: GPIO22
  scl: GPIO23

sensor:
  - platform: bmp581_i2c
    address: 0x47          # DFRobot default; ESPHome assumes 0x46
    pressure:
      name: Pressure
    temperature:
      name: Case temperature

light:
  - platform: status_led
    name: Status
    pin:
      number: GPIO15       # yellow user LED, lights when low
      inverted: true
      ignore_strapping_warning: true
```

## Assembly

![Open case](images/02_open.jpg)

1. Solder the four wires while both boards lie next to each other, 2 mm apart.
2. Magnet base only: glue the magnets into their pockets. Check the polarity first if two devices should stick to each other.
3. Press the XIAO down between the four side ribs with the USB socket at the open end. Lay the sensor board onto its two pegs.
4. Press the lid straight down until all four beads click.
5. To open it, put a flat screwdriver into the slot at the sensor end and twist.

BOOT and RESET are reached through the two 1.6 mm holes next to the USB socket, with a paper clip. BOOT is the one above the status LED window (left when you look into the USB socket with the lid up).

![Section](images/05_section.jpg)

![Inside](images/06_inside.jpg)

![Vents](images/03_vents.jpg)

## How the boards are held

![Section through the XIAO](images/09_xiao_hold.jpg)

No screws and no glue. Small ribs and tips overlap the boards by 0.05 to 0.2 mm and are crushed a little when the case is closed, which takes out the play:

| Direction | XIAO |
|---|---|
| Down | ledges under the four corners and under the USB socket |
| Up | two posts in the lid press on the rim of the metal shield |
| Sideways | two pointed ribs on each long side, between the solder pads |
| Lengthways | the wall at the USB end and two wedges on the divider in the lid. The divider also takes the force when a plug is pushed in |

The sensor board sits on two pegs and is held down by two posts, with less pressure than the XIAO because the sensor reacts to bending.

In the first print, both boards fit with the ribs and tips as drawn (`CRUSH` 0.10 mm). If a board still rattles in yours, raise `CRUSH` in `isobar_micro.py` by 0.05 mm. If the XIAO does not go in, shave the side ribs with a knife.

## Mounting

![Magnet base](images/07_magnets.jpg)

- `isobar_micro_base_magnets` is 2.4 mm thicker and holds two magnets behind a 0.6 mm skin.
- The flat base takes double-sided tape.
- On a steel surface the antenna sits only about 6 mm above the metal, which costs WiFi range. If the signal is weak, use tape on a non-metal surface. A U.FL plug does not fit under the lid.

## Snap fit

The lid of the first printed 5 × 7 cm case came off too easily, although it was calculated at 114 N. That case is now held by screws; this one has none and relies on the clip. The clip of this case is therefore tighter, and it held well in the first print: 0.10 mm clearance instead of 0.15 mm, taller beads on stiffer tongues, and beads that pull the lid down so that it does not rattle.

The first print used the normal base (`base`, 0.55 mm beads).

Finite-element estimate (`tools/clip_force.py`) for PETG with E = 1.7 GPa and friction 0.3:

| Print error of the overlap | `base` (bead 0.55 mm) | `base_strong` (bead 0.65 mm) |
|---|---|---|
| −0.2 mm | 88 N | 117 N |
| −0.1 mm | 124 N | 150 N |
| **as drawn** | **159 N** | **184 N** |
| +0.1 mm | 194 N | 217 N |

The tongues are strained by 2.2 % (`base`) and 2.6 % (`base_strong`) while the lid snaps on. That is fine for a case that is opened now and then, but do not make the beads much taller.

All bases fit the same lid. If the clip is not right, print only another base (about 4 g). For other values change `BEAD` in `isobar_micro.py`; up to 0.65 mm the lid stays the same.

## Changing the model

`isobar_micro.py` is the only source of geometry. The parameters are at the top.

```bash
pip install -r tools/requirements.txt
python tools/build.py --no-render      # print files and fit check
python tools/build.py                  # also the figures, needs tools/requirements-render.txt
```

Figure 08 is only rebuilt when the folder `isobar-case` lies next to this one.

## Heat

With the radio always on and 22 AWG wires, the XIAO raises the temperature reading of the BMP581 by about **7 K**: it settles at 32 °C, compared with 25 °C over USB, in a room at 23 to 24 °C. Over USB the radio is off and the processor runs at half its clock. With **Radio sleep** (WiFi settings of the viewer) it settles at about 27 °C.

A heat model calibrated with this value says that about half of the heat arrives through the copper of the four wires. Thinner wires help a little: about 6.3 K with 26 AWG and 5.9 K with 28 AWG. The [Isobar milli](../isobar-milli/README.md) keeps the sensor further away from the board.

The pressure reading shifts by about 0.7 Pa per °C, so for slow comparisons let the case warm up for 15 minutes first. Do not put the case in direct sunlight: the lid is transparent.

## Not verified yet

- The bases with the tighter clip (`_strong`) have not been printed. The clip forces in the table are calculated, not measured.
- The logger has run in the closed case for minutes, not for hours.
- The XIAO's size and part positions come from the caliper-checked model at [saudadez21/seeed-xiao-esp32c6-cad](https://github.com/saudadez21/seeed-xiao-esp32c6-cad) and Seeed's footprint. The sensor board's come from DFRobot's drawing and photo.

## Licence

"Isobar micro" by Noah Dornhecker is licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), see [LICENSE](LICENSE): print, change, share and sell it as long as you give credit. The scripts in `tools/` are MIT, like the [firmware and viewer](../../README.md#licence).
