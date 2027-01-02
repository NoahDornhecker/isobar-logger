# Isobar Logger

High-rate pressure logger for the BMP280, BME280 and BMP581 on a Teensy 4.1, Raspberry Pi Pico or XIAO ESP32-C6. The data comes over USB or, with the XIAO, over WiFi.

<p align="center"><img src="gui/images/viewer.png" alt="The viewer with a recording of a door being opened and closed" width="90%"></p>

*The viewer with a recording of a BMP581: a door being opened and closed, and below it one closing at full resolution.*

```
firmware/   PlatformIO project (Teensy 4.1, Pico, Pico W, Pico 2, Pico 2 W, XIAO ESP32-C6), one build per board for all sensors and settings
gui/        Standalone PyQt6 viewer: DataLogger plot widgets + settings panel; optional LECO publishing (pyleco)
android/    The viewer as an Android app, over USB or WiFi
hardware/   3D-printed cases for a BMP581 board (CadQuery models, print files, wiring): two for a Pico and one for a XIAO ESP32-C6
```

## Firmware

**Ready-made firmware:** the [releases page](https://github.com/NoahDornhecker/isobar-logger/releases/latest) has files for every board, with instructions for installing them. To build it yourself:

```
cd firmware
pio run -e teensy41 -t upload    # Teensy 4.1 (the default environment)
pio run -e pico -t upload        # Raspberry Pi Pico; also picow, pico2, pico2w
pio run -e xiao_c6 -t upload     # Seeed Studio XIAO ESP32-C6
```

Boards: Teensy 4.1 (PJRC core) and Raspberry Pi Pico / Pico W / Pico 2 / Pico 2 W (Earle Philhower's [arduino-pico](https://github.com/earlephilhower/arduino-pico) core, through the community PlatformIO platform; the first build downloads it), and the Seeed Studio XIAO ESP32-C6 (Espressif's Arduino core through [pioarduino](https://github.com/pioarduino/platform-espressif32); the first build downloads about 1 GB, and on Windows it has to run in PowerShell or cmd, not in Git Bash). All functions except the display are the same on every board; board-specific pins and helpers are in `firmware/src/platform.h`, and `#INFO` reports the board (`board=teensy41|pico|pico2|xiao_c6`).

**First upload to a Pico:** hold BOOTSEL while plugging it in, so it appears as a USB drive; `pio run -e pico -t upload` then flashes it (or copy `.pio/build/pico/firmware.uf2` onto the drive). Later uploads reset it over USB by themselves. If picotool then reports that it cannot connect (no driver on Windows), the Pico is waiting as a USB drive: copy the `.uf2` onto it.

**First upload to a XIAO:** plug it in and upload. If no port appears, hold B (BOOT) while plugging it in.

Differences that matter in practice:

- **USB:** the Pico has full-speed USB (12 Mbit/s) instead of the Teensy's 480 Mbit/s. Two BMP581 at full rate need about 0.25 Mbit/s, so both are far from the limit.
- **CPU:** RP2040 at 133 MHz / RP2350 at 150 MHz instead of 600 MHz. The firmware spends nearly all of its time waiting for the sensors, so the sample rates are the same; the bus timing (I²C at 1 MHz, SPI at 10 MHz) is identical.
- **XIAO ESP32-C6:** one core at 160 MHz for sampling and WiFi. With the radio off and one sensor it runs at 80 MHz, which keeps the sensor cooler. I²C runs at 400 kHz by default and at most 800 kHz, which is enough for one BMP581 at full rate. A BMP280 reaches 174 Sa/s at 400 kHz, because the next conversion starts before the last result is read. A faster bus hardly helps (177 Sa/s at 800 kHz, 176 Sa/s at 1 MHz).
- **Clock:** all boards time-stamp with their crystal (tens of ppm), so over hours `t` may drift from the PC clock by up to about a second.

Everything is set at runtime over USB serial (or WiFi). Up to two sensors can stream at the same time (sensor 1 and sensor 2, see below). At power-up the firmware auto-detects sensor 1 on I2C: BMP581 at 0x47 or 0x46, then BMP280 or BME280 at 0x77 or 0x76 (told apart by chip ID: 0x58 / 0x60). It then runs at the maximum rate.

| | BMP280 | BME280 | BMP581 |
|---|---|---|---|
| Pressure / temp. OSR | 1, 2, 4, 8, 16 | 1, 2, 4, 8, 16 | 1 … 128 |
| Humidity OSR | – | off, 1, 2, 4, 8, 16 | – |
| IIR coefficient | off, 2, 4, 8, 16 | off, 2, 4, 8, 16 (not applied to humidity) | off, 1, 3, 7, 15, 31, 63, 127 |
| Max-rate mode | back-to-back forced | back-to-back forced | continuous |
| Max rate at ×1/×1 | ~175 Sa/s (5.5 ms conversion + bus) | ~120 Sa/s with humidity ×1 (8.0 ms + bus); ~175 Sa/s with humidity off | 498 Sa/s (2.0 ms) |
| Set rate | software-timed forced, on an absolute schedule (no drift) | same | same |
| Output LSB | p 1/256 Pa, T 0.01 °C | p 1/256 Pa, T 0.01 °C, RH 1/1024 % | p 1/64 Pa, T 1/65536 °C |

Wiring:

| | Teensy 4.1 | Pico / Pico 2 (GP numbers) | XIAO ESP32-C6 (GPIO numbers) |
|---|---|---|---|
| I²C SDA / SCL | 18 / 19 | GP16 (pin 21) / GP17 (pin 22), as in the [Isobar](#case-hardwareisobar-case) and [Isobar milli](#case-for-the-bare-pico-hardwareisobar-milli) cases, or GP4 (pin 6) / GP5 (pin 7) | 22 (D4) / 23 (D5), as in the [Isobar micro](#case-for-the-xiao-hardwareisobar-micro) |
| SPI MOSI (sensor SDI) / MISO (sensor SDO) / SCK | 11 / 12 / 13 | GP19 (pin 25) / GP20 (pin 26) / GP18 (pin 24) | 18 (D10) / 20 (D9) / 19 (D8) |
| SPI chip selects (defaults) | 10 (sensor 1), 9 (sensor 2) | GP10 (pin 14), GP9 (pin 12) | none: choose a free pin |
| Allowed chip selects | 0–54 except the I²C/SPI pins | GP0–GP22 and GP28, except both I²C pairs and the SPI pins | 0, 1, 2, 21 (D0–D3), 16, 17 (D6, D7) |
| Sensor supply | 3.3 V pin | 3V3(OUT) (pin 36) | 3V3 |
| Display (optional) SDA / SCL | – | GP26 (pin 31) / GP27 (pin 32) | – |
| LED (blinks while streaming) | 13 | on-board LED (also on the W models) | on-board yellow LED |

- **I²C pins on the Pico:** the firmware looks for sensors on GP16/GP17 first, then on GP4/GP5, and uses the pair that answers (`sda=`, `scl=` in `#INFO`). Only one pair works at a time, so two I²C sensors must share it. A sensor left holding the bus by a reset in the middle of a read is clocked free automatically.
- **I2C:** Default clock is 1 MHz (400 kHz on the XIAO); use 1–2.2 kΩ pull-ups. Several sensors can share the bus, and the GUI switches between them. A BMP280 and a BME280 both use 0x76/0x77, so give them different addresses (SDO pin).
- **Two sensors:** the simplest setup is both on the same I2C bus with different addresses (two BMP581: SDO low = 0x46, SDO high = 0x47). They share the bus clock; at 1 MHz the bus is still mostly idle with two BMP581 at ~490 Sa/s each. Either sensor can also be on SPI with its own CS. For a sensor more than ~1 m away, lower the I2C clock or use SPI.
- **SPI:** CS is configurable (default 10, any free pin from the table). Default clock is 10 MHz (also the BMP280/BME280 maximum); the BMP581 allows up to 12 MHz.

### Display (Pico, optional)

A 1.3" OLED with an SH1106 (128 × 64, I²C, address 0x3C or 0x3D) on GP26/GP27, as in the [case](#case-hardwareisobar-case) with the OLED lid. The firmware finds it by itself, also when it is plugged in later, and it works without a PC on any USB power supply. It shows sensor 1:

- **Pressure and temperature**, averaged over half a second. This is the pressure at the sensor, not reduced to sea level as in weather reports (about 0.12 hPa less per metre of altitude).
- **Change over the last 3 h** with an arrow: level below 0.5 hPa, slanted up or down from 0.5, straight up or down from 3.6 hPa. After a start it gives the change so far (from about 8 min on, the arrow from 1 h on).
- **Curve of the last 6 h** with a tick per hour. The height is scaled to the data, but to at least 1 hPa. Each column is a mean over 169 s, so door pulses don't show.

The history is kept in RAM and starts again after a power cycle or with another sensor. Drawing and sending run on the Pico's second core. The code is in `firmware/src/screen.h` (history and layout) and `display.h` (SH1106; contrast and `UPSIDE_DOWN` at the top); `python firmware/tools/make_fonts.py` regenerates the fonts.

### WiFi (XIAO ESP32-C6)

The XIAO sends the data over USB or over WiFi, with the same protocol and at the full rate.

1. Connect the board by USB and open the settings (F2). The **WiFi** section appears for this board.
2. **Find** lists the networks the board receives. Choose one, type the password and press **Save on board**. The board tries the network and stores it only if the connection works. Otherwise it goes back to the one it had.
3. **Switch to WiFi** continues without the cable. From then on the board joins the network by itself on any USB power supply, and the viewer lists it by its address next to the COM ports. An address can also be typed into the port box.

Good to know:

- **Same network:** the viewer finds the board only if both are on the same local network (the computer can be on a cable). A typed address also works across networks if the network lets TCP port 5810 through. Guest networks often block connections between devices.
- **Which networks:** 2.4 GHz with a password (WPA2, WPA3) or open. Networks that ask for a user name, such as eduroam, are not supported.
- **Interruptions:** the board keeps the last 7–8 s at 500 Sa/s (longer at lower rates). About 4 s of that go into joining the network again, so a loss of the radio link of up to about 3 s leaves no hole in the recording. After a longer one the missing lines are counted as lost.
- **Radio off over USB:** while a viewer receives the data over USB, the board's radio is off and, with one sensor, the processor runs at half its clock, so the board stays cooler. It comes on briefly for **Find** and **Save on board** (each may cost a gap of some 10 ms), and it stays on when the viewer disconnects. The board is then back on the network after about 10 s; **Switch to WiFi** waits for that. If a viewer starts over USB before then, the board gives up the search for its network at once, without a gap in the samples. Only the first time after switching on, or with a new network, does it finish the attempt, which can cost a gap of about 0.1 s.
- **Radio sleep** (checkbox, off by default, saved on the board): over WiFi the radio sleeps between data packets, and the data arrives every 0.25 s instead of continuously. The board then draws about 60 mA instead of 90 mA at 5 V. In the closed Isobar micro the sensor settles at about 27 °C instead of 32 °C (25 °C over USB). The rate stays the same: no lost line in 35 minutes, and about one missed sample in 60,000.
- **Several access points:** the board joins the strongest one of the network when it starts. It does not change to a better one while it is connected; restart it after moving it.
- **One viewer at a time:** the last one that connects gets the data, over USB or WiFi.
- **Security:** the password goes to the board over USB and is stored there unencrypted. The viewer does not save it. The data itself is sent unencrypted, and anyone on the network can connect to the board and change the sensor settings; the WiFi network can only be changed over USB.
- **Measured** with a BMP581 on a XIAO in the closed Isobar micro: 492 Sa/s over WiFi, the sensor's full rate (another BMP581 on a Pico gives 493 over USB), with no lost line and no missed sample in 25 minutes. About one sample in 1000 is read 1 to 1.7 ms late, because the one core also runs the WiFi. A BMP280 gives 172 Sa/s over WiFi.
- **Interruptions tested** with a test build at 493 Sa/s: with the radio switched off for 3 s nothing was lost, for 5 s it was 0.7 s of data. It has not run for hours yet.

The code is in `firmware/src/net.h` and `gui/wifi.py`.

### Protocol (newline-terminated)

| Command | Action |
|---|---|
| `s` / `x` | start / stop streaming |
| `i` | print `#INFO` |
| `scan` | `#FOUND i2c bmp581@0x47 bmp280@0x76 bme280@0x77` |
| `sync <number>` | `#SYNC <number> <micros()>`, answered at once: compares the board's clock with the computer's (firmware 1.1.0 or newer) |
| `screen` | `#SCREEN <address or none> <picture as hex>`: what the display shows (Pico) |
| `wifi` / `wifi scan` | `#WIFI state=… ssid=<hex> ip=…` / one `#NET` line per network, then `#NETS` (XIAO) |
| `wifi sleep on` / `wifi sleep off` | let the radio sleep between data packets, saved on the board (XIAO) |
| `wifi join <name> <password>` / `wifi forget` | set or delete the network, name and password in hex, `-` for no password (XIAO, only over USB) |
| `resume` | first command on a new TCP connection: continue where the data stopped (XIAO) |
| `r <reg> [n]` / `r2 …` | raw register dump of sensor 1 / 2 (diagnostics) |
| `set2 k=v …` | the same keys for sensor 2, plus `sensor=off` (default at power-up; the GUI sends `auto`) |
| `set k=v …` | `sensor=auto\|bmp280\|bme280\|bmp581 bus=i2c\|spi addr=0x47\|auto cs=10 clk=<Hz> osr_p=.. osr_t=.. osr_h=.. iir=.. rate=<Hz>\|0` |

Values are snapped down to the nearest valid setting. `#INFO` reports what was actually applied and the version of the firmware (`fw=1.1.0`; 1.0.0 and older do not report one), including `conv_ms`, `p_lsb`, `T_lsb`, `osr_h` and `H_lsb`. Data lines have the form `seq,t_us,p_raw,T_raw`; a BME280 with humidity on appends `,H_raw` (RH = H_raw·H_lsb in %), and `#COLS` says which form is sent. `osr_h` is ignored by the BMP280 and BMP581. Sensor 2 reports with `#INFO2` / `#COLS2`, and its data lines start with `2:`. Both sensors' `t_us` come from the same `micros()` clock. `auto` never picks the address or chip select that the other sensor is using. A sensor that is not found is retried every second, so it can be plugged in later; sensor 2 on `auto` searches quietly. A sensor that stops answering is reported (`#ERR`, then `#INFO`/`#INFO2` with `ok=0`) and searched for again. `t_us` is `micros()` at the end of the conversion; it wraps after 71.6 min, and the GUI unwraps it.

## Cases

There are three independent 3D-printed cases. Their names follow the SI prefixes. The Isobar and the Isobar micro are also [on Printables](https://www.printables.com/model/1992621-isobar-case-for-a-bmp581-pressure-logger-xiao-esp3).

| Case | Board | Size | State |
|---|---|---|---|
| [Isobar](#case-hardwareisobar-case) | Pico on a 5 × 7 cm perfboard | 76.4 × 56.4 × 28.4 mm | printed |
| [Isobar milli](#case-for-the-bare-pico-hardwareisobar-milli) | bare Pico or Pico W | 79.1 × 27.2 × 11.7 mm | not printed yet |
| [Isobar micro](#case-for-the-xiao-hardwareisobar-micro) | bare XIAO ESP32-C6 | 43.6 × 25.2 × 10.6 mm | printed |

<p align="center"><img src="hardware/isobar-milli/images/08_sizes.jpg" alt="The three cases next to each other" width="70%"></p>

## Case (`hardware/isobar-case/`)

<!-- isobar-case:start - generated by the case's tools/build.py, do not edit -->
PETG case for the Pico and the BMP581 board on a 5 × 7 cm perfboard, 76.4 × 56.4 × 28.4 mm, closed with a snap fit and four M2 screws. The isobar pattern on the lid has its low over the sensor vent and its high over the BOOTSEL hole; the onboard LED shines through a thin window next to it. A wall plate with keyholes and magnets is optional, and a 33.4 mm high lid takes a 1.3" SH1106 OLED.

<p align="center"><img src="hardware/isobar-case/images/01_closed.jpg" alt="Closed case with the status LED on" width="70%"></p>

| Inside | Soldering map |
|---|---|
| <img src="hardware/isobar-case/images/02_open.jpg" alt="Lid lifted off the base" width="100%"> | <img src="hardware/isobar-case/images/07_board_layout.jpg" alt="Perfboard layout and the four I2C wires" width="100%"> |

| Lid | Wall mount |
|---|---|
| <img src="hardware/isobar-case/images/03_top.jpg" alt="Lid from above with vent, BOOTSEL hole and LED window" width="100%"> | <img src="hardware/isobar-case/images/12_on_the_wall.jpg" alt="Case mounted on a wall" width="100%"> |

| Lid with the 1.3" OLED | Wiring with the display |
|---|---|
| <img src="hardware/isobar-case/images/13_oled.jpg" alt="Case with the OLED lid" width="100%"> | <img src="hardware/isobar-case/images/15_oled_layout.jpg" alt="Perfboard layout with the display wires" width="100%"> |

Print files, parts list, assembly and all figures: [hardware/isobar-case/README.md](hardware/isobar-case/README.md)
<!-- isobar-case:end -->

## Case for the bare Pico (`hardware/isobar-milli/`)

Isobar milli is a flat case for a bare Raspberry Pi Pico or Pico W and the same BMP581 board, 79.1 × 27.2 × 11.7 mm. The boards lie end to end, joined by four wires of 22 AWG or thinner; the base has pockets for two optional magnets; no perfboard, no headers, no screws. It uses the same pins as the 5 × 7 cm case, so it runs the same firmware. It has not been printed yet.

| Closed | Wiring |
|---|---|
| <img src="hardware/isobar-milli/images/01_closed.jpg" alt="Closed Isobar milli" width="100%"> | <img src="hardware/isobar-milli/images/04_wiring.jpg" alt="The four wires between the Pico and the BMP581 board" width="100%"> |

Parts, printing, assembly and all figures: [hardware/isobar-milli/README.md](hardware/isobar-milli/README.md)

## Case for the XIAO (`hardware/isobar-micro/`)

Isobar micro is the smallest case, for a Seeed Studio XIAO ESP32-C6 and the same BMP581 board, 43.6 × 25.2 × 10.6 mm (2.4 mm more with the magnet base). The bare boards lie side by side, joined by four short wires; no perfboard, no headers, no screws. It has been printed and built once: everything fits, and the lid snaps on and holds. With the radio always on, the XIAO raises the sensor's temperature reading by about 7 K (measured with 22 AWG wires). It runs the same firmware, over USB or [WiFi](#wifi-xiao-esp32-c6); the case's readme also has an ESPHome configuration.

| Closed | Wiring |
|---|---|
| <img src="hardware/isobar-micro/images/01_closed.jpg" alt="Closed Isobar micro with a USB plug" width="100%"> | <img src="hardware/isobar-micro/images/04_wiring.jpg" alt="The four wires between the XIAO and the BMP581 board" width="100%"> |

Parts, printing, assembly and all figures: [hardware/isobar-micro/README.md](hardware/isobar-micro/README.md)

## GUI

```
pip install -r gui/requirements.txt
python gui/isobar_logger.py               # Ctrl+R connects
python gui/isobar_logger.py --port COM5
python gui/isobar_logger.py --port 192.168.1.20   # a board on WiFi
python gui/isobar_logger.py --simulate    # emulated 2× BMP581 + BMP280 + BME280, honours all settings
```

Shortcuts: Ctrl+R connect · Ctrl+O open recordings · Ctrl+S save CSV · Ctrl+N note · Ctrl+L clear · Ctrl+P / Ctrl+M add a plot / multi-axis plot · F2 settings · F3 events · F4 noise and stability · Ctrl+T theme.

### Settings panel (F2)

- **Controls:** sensor, bus, I2C address / SPI CS, bus clock, pressure and temperature OSR, humidity OSR (BME280 only), IIR coefficient, and rate (max or Hz).
- **Second sensor:** Auto (default: use a second sensor whenever one is found), Off, or a sensor type, plus bus and address / CS. It uses the same acquisition settings as sensor 1. This section, the sensor-2 readout and the sensor-2 plot channels only appear while a second sensor runs (or its data is still stored), or when **Scan bus** finds two or more sensors.
- **Apply (Ctrl+Enter)** reconfigures the logger board. By default it also clears the stored data, so one recording contains a single configuration.
- **Performance table:** datasheet predictions next to measured values:
  - conversion time / dt jitter
  - sample rate
  - σ(p): the measured value is over the last ~2 s with a linear trend removed
  - noise density σ/√(f/2)
  - IIR −3 dB bandwidth
- **Device:** the settings the firmware actually applied, and the sensors found by **Scan bus**.
- **Board name and ID** (`gui/boards.py`, Device section): every board has a factory ID, which it reports as its USB serial number; no firmware support is needed. Give a connected board a name, e.g. where it stands. The viewer remembers it by the ID, so it stays right when the COM port changes, and shows it in the status bar. The ID belongs to the board, not to the sensor wired to it.
- **PC clock** (Device section, firmware 1.1.0 or newer): how far the computer's clock is ahead of the time axis, and after 5 minutes the drift in ppm. See [Clock comparison](#clock-comparison-guiclocksyncpy).
- Settings are saved and sent automatically on the next connect.

### Look

- **Themes:** dark graphite and light, with a brass accent (Ctrl+T switches; the choice is saved). `--theme light|dark` overrides it at start.
- **Readout strip** above the plots: live pressure, Δp against the 10 s median (door events show up here), temperature, humidity (only while a BME280 delivers it), sample rate and noise σ.
- **Status bar, right:** the sample counts and what is missing (`gui/dropouts.py`), e.g. `No lost lines · 12 missed samples (1 gap)`. *Lost lines* have a sequence number but never arrived over USB or WiFi. *Missed samples* were never taken, because the sensor connection hung or the board was busy; they have no number and only show as spikes in `dt`. A gap is a spacing of at least 1.5× the usual one around it. A sample that was only read late is not counted: the next spacings are shorter by the same amount. Hover for the longest gap and the time of the last one. Opened recordings are checked in full.
- **Font:** Barlow, bundled in `gui/fonts/` (SIL OFL). Tabular figures are made the default so live numbers don't jitter.
- **Icon:** a brass barometer dial with a door pressure pulse, in `gui/icons/` (window, taskbar and Alt+Tab). `python gui/icons/make_icon.py` regenerates the SVGs and the multi-size `app.ico`, which can also be used for a desktop shortcut.
- **Trace colours** were checked for colour-vision deficiency and contrast against the plot background in both themes.

### Plots

- The plots are the DataLogger's own `SinglePlotWidget` and `MultiPlotWidget` (pyleco-extras, MIT), vendored in `gui/datalogger_plots/`. Changes: `pint` is optional, the window box counts seconds, a plot keeps a channel that is missing right now, and the plots ask the main window for display data (see below).
- All raw samples are stored and shown. Long ranges are drawn as a min/max envelope (1–4 chunks per screen pixel) taken from a pyramid that grows with the data, so single spikes stay visible and a frame costs the same at 100 k or 20 M samples (about 7 ms for two plots). Zoom in (mouse wheel or drag) and the raw samples come back; right-click → *View All* returns to following the data.
- `t` is the **time of day in seconds since midnight UTC**, the same time base as the pyleco DataLogger's `time`, so both records line up directly (Central European time is UTC+1 in winter, UTC+2 in summer). It is anchored to the PC clock when streaming starts and then counted with the board's microsecond stamps, so the sample spacing stays exact; the board's crystal is off by some tens of ppm, a few seconds per day, which the [clock comparison](#clock-comparison-guiclocksyncpy) records. A record that runs past midnight keeps counting beyond 86400 s. The CSV header names the day (`t_s = seconds since midnight UTC of YYYY-MM-DD`).
- Channels: `t` (s), `p` (Pa), `T` (°C), `RH` (%, BME280 only, otherwise empty), `dt` (ms), `seq`. With a second sensor also `p2`, `T2`, `RH2`, `dt2`, `seq2` (its own samples on the same time axis) and `dp12` = p − p2, with p2 interpolated to sensor 1's sample times. `p_tc` and `p_tc2` are p and p2 with the [temperature correction](#temperature-correction-guicorrectionpy). `pavg` = (p + p2)/2 on the same times, with the zeroed offset taken out (= p − dp12/2): two independent sensors averaged, so about √2 less noise than either one. Without Zero it sits halfway between the two.
- Saving with two sensors writes `<name>.csv` (sensor 1 plus a `dp12` column) and `<name>_sensor2.csv` (sensor 2's own samples). Ctrl+S saves everything to CSV, with the device settings in the header. Writing takes about 1.5 s per million samples and runs in the background (progress in the status bar), so recording and plotting go on; samples that arrive after you pressed Save are not in the file.

### Two sensors: zeroing p − p2

Two sensors differ by a fixed offset, typically a few to tens of Pa. **Zero** (second-sensor section) takes the median of p − p2 over the last 10 s as the offset and subtracts it from `dp12`, for the stored data and from then on, so p − p2 shows changes between the sensors (readout, plots, LECO), and `pavg` sits at sensor 1's level. **Reset** removes it. The offset is saved, and Save CSV notes it in the header (`dp12 = p - p2 - <offset> Pa`). p and p2 themselves stay as measured.

### Display filters

Extra channels for the plots (Display filters section): `p_lp`, the moving average of p over the low-pass time (default 0.1 s, smooths the noise), and `p_hp`, p minus its moving average over the high-pass time (default 10 s, removes the weather drift so pulses stand out). With a second sensor also `p_lp2` and `p_hp2`. Both are causal, so they follow live data, and exact for uneven spacing. A running sum keeps them cheap even with a 1 h window (0.4 ms per batch). Changing a time recomputes them over all data. The recorded data and all files stay raw.

### Temperature correction (`gui/correction.py`)

The pressure a sensor reports depends slightly on its temperature. The channels `p_tc` and `p_tc2` correct that: p_tc = p − offset − coefficient · (T − reference temperature). The values belong to the board and its sensor 1 or 2 and are remembered by the board ID. p and the samples in all files stay as measured; the files name the correction in their header (`# correction offset_Pa=… coef_Pa_per_K=… T_ref_degC=…`), and opening them applies it again (or the board's present one, if it has one).

- **Fit…** finds the values. One sensor alone cannot tell its temperature drift from the weather, so it needs a second one that stood next to it at the same height: either sensor 2 of the same board or the recording of another board. It compares means over 10 s and ignores outliers such as a touched sensor.
- The temperature must have changed by at least 1 K, better several, over at least 5 minutes in common. Warming one of the sensors slowly works; several hours give better values than minutes, and the result shows its uncertainty before you accept it.
- The fit makes the sensor agree with the *other* one. It removes the difference between the two, not the error that both have in common.

### Automatic saving (`gui/recording.py`)

With **Save all samples automatically** (Recording section, on by default) every sample is written to disk while it is recorded, so a crash or a full memory loses at most about a second, a power cut about two.

- Files go to the folder shown (default `Documents/Isobar logs`), one per sensor (`<start>_<sensor>.csv`, `<start>_<sensor>_sensor2.csv`; with a named board `<start>_<sensor>_<name>.csv`) in the same format as Save CSV, so **Open** reads them directly. `dp12` and `pavg` are not written; they follow from the two files (and are rebuilt when you open them).
- A new file starts every hour, 6 hours or day (aligned to UTC like the time axis), when the sensor settings, the board or its name change (the header describes them) and when the data is cleared.
- The header line `# board_id=… board_name=…` tells which board recorded the file. Opening a recording shows it again.
- To record several boards at once, start one viewer per board. If two files would get the same name, the second one gets `-2`.
- **If writing fails** (network folder offline, drive unplugged, disk full), an alarm says so and the samples stay in memory. The viewer tries again every 5 s; then a new file starts with everything that is missing, and so do the notes and alarms. Clearing the data or closing the viewer meanwhile asks first, and closing offers Save CSV.
- **Finished files** stay CSV, are compressed (`.csv.gz`, the default, about 4× smaller) or become Parquet (about 6× smaller, see below). The file being written is always plain CSV, readable after a crash. Disk use is about 55 bytes per sample: 2.4 GB per day at 500 Sa/s, 0.6 GB compressed, 0.4 GB as Parquet.
- **In memory** limits how much the viewer keeps (last hour / 6 h / 24 h). Older samples leave the memory and the plots but stay in the files, so the viewer can run for weeks. The limit only applies while saving automatically; Save CSV then saves what is still in memory.

### Parquet (optional, `gui/parquet.py`)

Needs `pip install pyarrow`. Parquet files are smaller than compressed CSV, and pandas, Polars, DuckDB or MATLAB read them directly and much faster: `pandas.read_parquet("….parquet")`. The columns have the same names, the values are the same to the last digit, and the header lines are kept in the metadata (`isobar_header`). The CSV file is only removed when its copy is complete and on the disk. Events stay in their own CSV file.

`python gui/parquet.py <files>` converts recordings in both directions and keeps the originals. The viewer 1.0.0 and the Android app cannot open Parquet files; convert them back to CSV for that.

### Clock comparison (`gui/clocksync.py`)

The time axis is set to the computer's clock when the samples start and then counts with the board's crystal. So that recordings of several boards can be compared over hours, the viewer asks the board for its clock every minute (10 questions, the one with the fastest answer counts). The result goes to the events file as an entry `clock` with `offset` (to be added to the recording's times) and `error`, both in seconds. The samples themselves stay as they are, and nothing extra happens with older firmware.

With **Opened recordings: times by the PC clock** (Recording section, off by default) the viewer moves the times of opened recordings by these offsets, events included. This corrects the board's clock, not the computer's: with two computers, both must be set by the same time server.

### Opening recordings (Ctrl+O)

**Open** loads saved recordings into the viewer (disconnected), with all its tools: zoom, evaluation, events, analysis. Use it for files from Save CSV or the auto-save, `.csv`, `.csv.gz` or `.parquet`.

- Select several files to see them as one record (e.g. the hourly auto-save files of a day). They are joined in time order and duplicates are dropped.
- The sensor 2 file and the events file next to a sensor 1 file are found automatically. Notes and alarms come from the events file; pulses are detected again with the current threshold.
- p − p2 and the display filters are recomputed. A torn last line (file written during a crash) is skipped. Older files without a time line get clock times from their save time.
- Reading takes about 0.8 s per million lines in the background (a 590 MB file with 10.9 M samples: 9 s). Opened data is not saved again by the auto-save.

### Events (F3, `gui/events.py`)

**Detect pulses** finds door and window pulses live: p low-passed at 10 Hz (zero phase) minus a 5 s running median; every stretch above the threshold is an event, stretches closer than 1.5 s merge. On a recording of 9 h the live detector finds the same 82 events as an analysis of the whole file at once (peaks within 0.05 Pa).

- The event log (bottom dock) lists time, class, peak, FWHM, 10–90 % rise, duration and, with a second sensor, its peak and delay (cross-correlation). Events are reported about 5 s after the pulse (the filter needs data on both sides).
- Every event is a dashed marker line in the plots with a time axis. Double-click a row to zoom the plots to it; the plot's "A" button returns to live.
- Events go to `<file>_events.csv` next to the auto-save files, and Save CSV writes `<name>_events.csv`.
- **Notes (Ctrl+N):** type a note such as "door open" or "laser relocked". It gets the time of the key press (not of when you finish typing), appears in the log and as a green marker labelled with its text, and is saved with the events.
- The threshold should be about 5× the noise of the filtered signal: 7 Pa worked for the BMP280 at OSR ×1; the BMP581 allows less.

### Noise and stability (F4, `gui/analysis.py`)

The Analysis dock shows, for a chosen channel over the last 10 s to 1 h (or all data):

- **Amplitude spectral density** (Welch, Hann, 50 % overlap, linear detrend; unit/√Hz). It shows the white-noise floor, the IIR roll-off and periodic disturbances such as ventilation, pumps or building sway as peaks.
- **Allan deviation** (overlapping), from one sample to a third of the record. White noise falls as τ^-1/2; where the curve turns up, drift takes over, and its minimum is the best averaging time.
- For p, p2, dp12 and pavg a dashed line shows the datasheet noise density at the running settings (ASD flat at d, ADEV = d/√(2τ)). The summary gives the measured floor, σ and the lowest Allan deviation.
- **Update every 2 s** refreshes it live. The computation runs in a background thread (about 0.5 s for an hour at 500 Sa/s).

### Alarms (`gui/alarms.py`)

Alarms are set in the Alarms section and are only raised while streaming live:

- **Pressure outside** a range: the mean of the last second, so a single noisy sample or a door pulse does not trigger it.
- **A sensor stops sending** (on by default): no samples from a running sensor for 2 s (or five sample intervals at a slow fixed rate), or the connection broke (unplugged, board reset).
- **Pulse stronger than** a limit (needs Detect pulses).
- **Auto-save failed:** automatic saving is on, but cannot write. This one is always on.

An alarm shows as a red banner in the status bar and as entries in the event log when it starts and when it clears (with its duration). With **Beep** you also hear it start. When LECO publishing is on, the DataLogger gets `alarm` (1 while any alarm is on, else 0), unless all alarms and automatic saving are off.

### Publishing to a pyleco DataLogger (optional, `gui/leco.py`)

Turn on **Publish live values** in the LECO section of the settings panel. This needs `pip install pyleco` and, on the host, a running Coordinator and proxy server (the usual LECO setup of the DataLogger). The switch and its fields are saved.

- **Name** (default `IsobarLogger`), **Host** (default `localhost`, the computer running the Coordinator and proxy server), **Namespace** (leave empty: a short sign-in at the Coordinator asks for it; retried every 5 s while no Coordinator answers), **Rate**.
- Each message carries the statistics of the samples since the previous one: `p` (mean), `p_min`, `p_max`, `dp` (against the 10 s median, as in the readout), `T`; `RH` with a BME280 measuring humidity; `p2`, `T2`, `dp12`, `pavg` with a second sensor. The settings panel lists the variable names to enter in the DataLogger, e.g. `IsobarLogger.p`.
- **Rate:** the DataLogger averages what arrives between two of its data points, so publish about twice as fast as it samples. The default of 50 Hz suits a DataLogger at 20 Hz: every data point gets at least one message. At equal rates, phase drift would leave some data points empty and give others two values.
- The DataLogger's value at time τ covers roughly the 50 ms ending 25 ms before τ (serial batching and the publish interval). The full-rate data stays in the viewer and its CSV, on the same time axis.
- Publishing never blocks the recording. Without a proxy server the messages are simply dropped (ZeroMQ cannot tell), so check the DataLogger when setting up.

## Recorder without a window (`gui/recorder.py`)

Records a board for weeks without a screen, e.g. on a Raspberry Pi, and can publish the values to Home Assistant. It needs Python 3.11 or newer, numpy and pyserial, but no Qt.

```
pip install -r gui/requirements-recorder.txt
python gui/recorder.py                                  # the first board on USB
python gui/recorder.py --port 192.168.1.20 --name Attic --folder ~/isobar
python gui/recorder.py --config recorder.toml           # all settings: gui/recorder.example.toml
```

- The files are the same as the viewer's, with the same care: what cannot be written stays in memory and is saved later. Open them with the viewer, also while the recorder runs.
- A board that is unplugged or switched off is looked for until it is back. Ctrl+C or SIGTERM closes the files and ends the recorder.
- One program at a time can use a board: stop the recorder before the viewer connects to the same one.
- On Linux the user must be allowed to use serial ports: `sudo usermod -aG dialout $USER`, then sign in again.

**Home Assistant:** `pip install "paho-mqtt>=2"` and add `--mqtt <server>` (or the `[mqtt]` section of the settings file, for user, password file and TLS). With Home Assistant's MQTT integration the board appears by itself as a device with pressure (mean, lowest and highest of the last 10 s), temperature, humidity, sample rate, missed samples and a warning when saving fails. Everybody else finds the values as JSON under `isobar/<board ID>/state` and `online`/`offline` under `…/status`. A server that is not reachable never holds up the recording.

**Start with the computer** (systemd), as `/etc/systemd/system/isobar.service`, then `sudo systemctl enable --now isobar`:

```
[Unit]
Description=Isobar Logger recorder
After=network-online.target
Wants=network-online.target

[Service]
User=pi
ExecStart=/home/pi/isobar-logger/venv/bin/python /home/pi/isobar-logger/gui/recorder.py --config /home/pi/recorder.toml
Restart=on-failure
TimeoutStopSec=40

[Install]
WantedBy=multi-user.target
```

## Android app (`android/`)

The viewer for the phone: the same boards, files and analysis, over WiFi (XIAO) or a USB cable, and it goes on recording with the screen off. It needs Android 8 or newer; the boards need no other firmware. Installation, differences from the desktop viewer and how to build it are in [android/README.md](android/README.md).

<p align="center">
<img src="android/images/plots.png" alt="Plots in the app" width="30%">
<img src="android/images/events.png" alt="Detected pulses in the app" width="30%">
<img src="android/images/analysis.png" alt="Noise analysis in the app" width="30%">
</p>

## Tests

GitHub runs all of them on every push (`.github/workflows/tests.yml`) and builds the firmware for every board. None needs a board or a sensor.

- **Viewer:** `pip install -r tests/requirements.txt`, then `python -m pytest tests`. Auto-save on a drive that fails, is full or unplugged, opening recordings, closing with unsaved samples, clock comparison, temperature correction, Parquet, and the recorder with an emulated board and a local MQTT server. The tests use settings and folders of their own.
- **BMP581 driver:** in `firmware/host_test`, `g++ -std=c++17 -O2 -Istub -I../src polling.cpp -o polling && ./polling`. Counts the bus transfers per sample with an emulated sensor, also long after power-up.
- **Android app:** `android/tools/test_desktop.sh gui` on Ubuntu or Debian, see [android/README.md](android/README.md#tests).

## Datasheet numbers used (`gui/sensor_specs.py`)

- **BMP280:** conversion time typ = 1 + 2·osr_t + 2·osr_p + 0.5 ms. Pressure noise (Pa RMS) by OSR and IIR is taken from the datasheet table; ×1 with IIR off gives 3.3 Pa.
- **BME280:** conversion time typ = 1 + 2·osr_t + (2·osr_p + 0.5) + (2·osr_h + 0.5) ms; the humidity term drops out with humidity off. Pressure noise uses the BMP280 table.
- **BMP581:** conversion time = t_p(osr_p) + t_t(osr_t), with t_p = 1.0 / 1.7 / 2.9 / 5.4 / 10.4 / 20.4 / 40.4 / 80.4 ms and t_t = 1.0 / 1.1 / 1.5 / 2.1 / 3.3 / 5.8 / 10.8 / 20.8 ms. Noise at IIR off is 0.78 / 0.58 / 0.41 / 0.30 / 0.21 / 0.15 / 0.11 / 0.08 Pa. IIR bandwidths come from Table 10. With the IIR on, σ is estimated from a first-order filter (marked ≈).

## Licence

- **Firmware, viewer and Android app:** MIT, see [LICENSE](LICENSE).
- **All three cases** (`hardware/isobar-case/`, `hardware/isobar-milli/` and `hardware/isobar-micro/`: models, print files, figures and text): [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), see the LICENSE in each folder ([Isobar](hardware/isobar-case/LICENSE), [milli](hardware/isobar-milli/LICENSE), [micro](hardware/isobar-micro/LICENSE)). You may print, change, share and sell them as long as you credit Noah Dornhecker. The scripts in their `tools/` folders are MIT.
- **From others, under their own licences:** the plot widgets in `gui/datalogger_plots/` (MIT, Benedikt Burger), the Barlow fonts in `gui/fonts/` and the app (SIL OFL 1.1) and the display font in `firmware/src/screen_fonts.h` (DejaVu Sans, [licence](firmware/LICENSE_DEJAVU)).
