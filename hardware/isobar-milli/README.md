# Isobar milli

A 79 × 27 × 12 mm case for a **Raspberry Pi Pico or Pico W** and a **DFRobot Fermion BMP581** (SEN0667). The boards lie end to end and are joined by four wires. No perfboard, no headers, no screws. Pico 2 and Pico 2 W have the same outline and connectors.

> **Status:** not printed yet. See [Not verified yet](#not-verified-yet).

![Closed case](images/01_closed.jpg)

The names follow the SI prefixes, because they give real pressure units: a millibar is 1 hPa, the unit of the weather map, and a microbar is 0.1 Pa.

| | Isobar | **Isobar milli** | Isobar micro |
|---|---|---|---|
| Board | Pico on 5 × 7 cm perfboard | bare Pico or Pico W | bare XIAO ESP32-C6 |
| Outer size | 76.4 × 56.4 × 28.4 mm | 79.1 × 27.2 × 11.7 mm | 43.6 × 25.2 × 10.6 mm |
| Outer volume | 122 cm³ | 25 cm³ | 12 cm³ |

![The three cases](images/08_sizes.jpg)

## Parts

| Part | Quantity |
|---|---|
| Pico or Pico W, **bare**. The H and WH versions have headers and do not fit | 1 |
| DFRobot Fermion BMP581 (SEN0667), **bare, without pin headers** | 1 |
| Insulated wire, 22 AWG or thinner (at most 1.7 mm over the insulation): one of about 60 mm, three of about 35 mm | 4 |
| Lid `isobar_milli_lid.stl`, transparent neon green PETG | 1 |
| Base `isobar_milli_base.stl`, Galaxy Black PETG. `isobar_milli_base_strong.stl` has a tighter clip | 1 |
| Magnets 10 × 3 mm, optional. The base has pockets for them that may stay empty | 2 |

## Printing

PETG, 0.4 mm nozzle, 0.2 mm layers (0.15 mm looks better on the lid), 3 perimeters, no supports. The files are already in print orientation: the lid lies face down. About 14 g at 100 % infill. The same settings as for the Isobar micro, whose clip and ribs worked at the first attempt, are the best start.

## Wiring

![Wiring](images/04_wiring.jpg)

| Pico pin | Name | BMP581 board |
|---|---|---|
| 36 | 3V3(OUT) | 3V3 |
| 23 | GND | GND |
| 22 | GP17, I2C0 SCL | SCL |
| 21 | GP16, I2C0 SDA | SDA |

These are the same pins as in the 5 × 7 cm case, so the same [firmware](../../README.md#firmware) runs in both.

All four wires leave the Pico on the side of pins 21 to 40 and run **under** the boards, in the 4 mm between board and floor. They pass the open end of the low wall. Lay them in this order:

1. 3V3 on the floor, straight along under the pin row.
2. GND also on the floor, beside it and further inside.
3. SCL on top of GND.
4. SDA straight out of pin 21, then **up into the free space between the two walls**, over SCL, and down again to the sensor.

![How the wires cross](images/09_wires.jpg)

The layout is made for 22 AWG hook-up wire with up to 1.7 mm over the insulation. Stranded wire with soft insulation is the easiest to bend. Check that no wire stands above the boards outside the gap between the two walls before you close the lid. Solder from below, trim the joints to 1.4 mm or less, and leave CSB, SDO and INT open.

ESPHome, Pico W:

```yaml
rp2:
  board: rpipicow

i2c:
  sda: GPIO16
  scl: GPIO17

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
    pin: LED               # sits on the WiFi chip of the Pico W; the plain Pico uses GPIO25
```

## Assembly

![Open case](images/02_open.jpg)

1. Solder the four wires while both boards lie end to end, 7 mm apart.
2. Optional: press the two magnets into their pockets, with a drop of glue. Check the polarity first if two devices should stick to each other.
3. Press the Pico down between the four side ribs with the USB socket at the open end. Lay the wires into the gap at the end of the low wall (see Wiring). Lay the sensor board onto its two pegs.
4. Start the lid at one end and press it down along its length until all six beads click.
5. To open it, put a flat screwdriver into the slot at the sensor end and twist.

BOOTSEL is reached with a paper clip through the hole in the middle of the "high". The onboard LED shines through a thin spot next to it. Both positions are the same on the Pico and the Pico W.

![Section](images/05_section.jpg)

![Inside](images/06_inside.jpg)

![Vents](images/03_vents.jpg)

## Heat

In the Isobar micro, WiFi raises the temperature reading of the BMP581 by 7 K (Noah's measurement, with 22 AWG wires). A steady-state heat model of both cases, calibrated with that value, gives:

| Wires, at the same heat output | Isobar micro | Isobar milli |
|---|---|---|
| **22 AWG** | **7 K (measured)** | **about 3.3 K** |
| 26 AWG | about 6.3 K | about 2.8 K |
| 28 AWG | about 5.9 K | about 2.4 K |
| 30 AWG | about 5.4 K | about 2.1 K |

- In this case most of the heat arrives **through the copper of the wires**: without them the model gives only 0.8 K. 26 or 28 AWG is a good compromise if 22 AWG warms the sensor too much.
- The boards are 7 mm apart instead of 2 mm, with two walls and 4 mm of vented air between them, and the larger surface gives off more heat.
- These are estimates, good for comparing the two cases. The real value depends on how much power the board uses with WiFi, which nobody has measured here.

The sensor compensates its pressure reading, but not perfectly: in the Isobar micro it shifts by about 0.7 Pa per °C, so let the case warm up before slow comparisons. For room temperature, use a sensor outside the case.

## How the boards are held

The same way as in the Isobar micro: small ribs and tips overlap the boards by 0.05 to 0.2 mm and are crushed a little when the case is closed. The Pico rests on two blocks at the USB end, a post under BOOTSEL and a low wall at the other end. Four posts in the lid press on it right above those supports. Four ribs hold it sideways and two wedges push it against the wall at the USB end.

If a board rattles, raise `CRUSH` in `isobar_milli.py` by 0.05 mm. If the Pico does not go in, shave the side ribs with a knife.

## Mounting

![Magnets](images/07_magnets.jpg)

- The base has two pockets for magnets, under the boards and behind a 0.6 mm skin. They add no height.
- Without magnets, use double-sided tape.
- Pico W: the antenna is at the end that faces the sensor. Raspberry Pi advises keeping metal away from it, so prefer a non-metal surface. On steel it sits about 6 mm above the metal, which costs range.

## Snap fit

Six smaller beads instead of the four of the Isobar micro, with about the same total force. Finite-element estimate (`tools/clip_force.py`) for PETG with E = 1.7 GPa and friction 0.3:

| Print error of the overlap | `base` (bead 0.50 mm) | `base_strong` (bead 0.60 mm) |
|---|---|---|
| −0.1 mm | 116 N | 146 N |
| **as drawn** | **155 N** | **183 N** |
| +0.1 mm | 193 N | 219 N |

The tongues are strained by 1.9 % (`base`) and 2.3 % (`base_strong`) while the lid snaps on. Both bases fit the same lid.

## Changing the model

`isobar_milli.py` is the only source of geometry. The parameters are at the top.

```bash
pip install -r tools/requirements.txt
python tools/build.py --no-render      # print files and fit check
python tools/build.py                  # also the figures, needs tools/requirements-render.txt
```

Figure 08 is only rebuilt when the folders `isobar-case` and `isobar-micro` lie next to this one.

## Not verified yet

- This case has not been printed. The clip, ribs and wall thicknesses are those of the Isobar micro, which Noah printed and which fits.
- Part positions of the Pico and Pico W come from Raspberry Pi's mechanical drawing and the [Ki-Lime Pi Pico](https://github.com/recursivenomad/ki-lime-pi-pico) library. The Pico 2 and Pico 2 W were not checked part by part.
- The heat values are calculated.

## Licence

"Isobar milli" by Noah Dornhecker is licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), see [LICENSE](LICENSE): print, change, share and sell it as long as you give credit. The scripts in `tools/` are MIT, like the [firmware and viewer](../../README.md#licence).
