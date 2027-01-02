# Isobar Logger for Android

The desktop viewer (`gui/`) of the Isobar Logger as an Android app: the same boards, protocol, files and analysis. The boards need no new firmware.

<p align="center">
<img src="images/plots.png" alt="Plots" width="30%">
<img src="images/events.png" alt="Detected pulses" width="30%">
<img src="images/analysis.png" alt="Noise density and Allan deviation" width="30%">
</p>

**Needs** Android 8 or newer with an up-to-date Android System WebView, and for a cable connection a phone that supports USB host (OTG).

**State:** the engine is tested against the desktop viewer and an emulated board (see [Tests](#tests)). Version 1.2 runs on a phone with a XIAO at the full 493 samples per second, over WiFi and over USB. (Version 1.0 only reached 335 over USB; see [USB and the XIAO](#usb-and-the-xiao) for the cause.)

## Install

Download the `.apk` file from the [releases](https://github.com/NoahDornhecker/isobar-logger/releases) on the phone and open it (Android asks once to allow installing from that app), or use `adb install` from a computer.

- **USB:** plug the board in with a USB-C cable or an OTG adapter. Android offers to open the app and asks for permission to use the board. Then **Connect**.
- **WiFi (XIAO):** phone and board in the same network. Tap the name at the top left; boards that answer are listed, or type an address.
- **Without hardware:** choose *Simulator*.
- **Android ends apps in the background?** For recordings over hours, set the battery usage of the app to "unrestricted" in the system settings.

## What is different from the desktop viewer

| Desktop | App |
|---|---|
| Docks, toolbar | Pages: Plots, Events, Analysis, Settings; on tablets side by side |
| Mouse in the plots | Drag to move in time, pinch sideways to zoom time, pinch vertically to zoom values, drag the y axis to move it, tap for values, double tap or **Live** to follow again |
| Pens typed as `n,colour` | A list with channel, colour and axis (left, right 1, right 2) |
| Any folder | A folder in Documents or Download (default `Documents/Isobar logs`), so other apps and a computer can read it |
| Save dialog | Saves into that folder, and can share the files |
| Keeps everything in memory | The last 6 h by default (Settings, Recording). Older samples stay in the files |
| x-y plots draw every sample | Above 20,000 samples every n-th one |
| LECO host `localhost` | Has to be entered |
| `--port`, `--simulate` | `adb shell am start -n isobarlogger.viewer/.MainActivity --es port 192.168.1.20` or `--ez simulate true` |

Added for the phone: it records with the screen off (a notification shows pressure and rate), alarms arrive as notifications while the app is not visible (also when automatic saving fails, for example because the storage is full; the samples then stay in the app and are saved later), and an unplugged board or a lost connection keeps its message in the status line.

Files are the same in both directions: the desktop viewer opens the app's CSV files and the other way round. Only the desktop viewer has Parquet files, the clock comparison and the temperature correction: the app cannot open Parquet, and it ignores the other two when it opens a file that has them.

## Code

```
app/src/main/java/isobarlogger/core/     engine, plain Kotlin without Android classes; one file per Python module
app/src/main/java/isobarlogger/viewer/   Android: USB driver, service, files, notifications
app/src/main/assets/www/                 user interface (HTML, canvas), shown in a WebView; it asks the engine for data by /api/... requests, which are answered inside the app
desktop/                                 runs engine and interface on a computer; tests
tools/                                   build and test scripts, app icon
```

Samples are kept in memory-mapped scratch files in the app's cache folder (about 90 MB per hour at 500 Sa/s and sensor), because the heap of an Android app is small.

## Build

- **Android Studio:** open this folder. (Not tried yet: it was made on a computer without access to Google's Maven repository.)
- **Without Android Studio**, on Ubuntu or Debian (also in WSL), with tools from the distribution only: `tools/build_apk.sh`, packages in its header. This is how the APK was made.

The key that signs the published app is not in the repository. Without it both builds still work, but Android does not install them over the published app: uninstall that one first (recordings stay, the app's settings are lost). To sign with a key of your own, put a `keystore.properties` with `storeFile`, `storePassword`, `keyAlias` and `keyPassword` into this folder, or set `KEYSTORE` and `KEYSTORE_PASS` for `build_apk.sh`.

## USB and the XIAO

The firmware is built with Arduino core 3.3.13 (platform `55.03.313`). With this version, each time the USB host asks the board for data, the processor is interrupted, also when there is nothing to send ([arduino-esp32 #13141](https://github.com/espressif/arduino-esp32/issues/13141)). Version 1.0 of the app had requests waiting all the time, so the phone asked without a break. With one sensor and the radio off the XIAO runs at 80 MHz, which fits the loss of samples over USB but not over WiFi (160 MHz).

Since version 1.1 `UsbLink.kt` reads boards with Espressif's vendor ID in turns: it collects everything, then leaves the board alone for 10 ms. The Teensy and the Pico are read as before.

Core 3.3.12 (platform `55.03.312`) does not have this interrupt, but going back to it is not a way out: there `Serial` stays true after the computer has closed the port, for as long as the cable is plugged in. The firmware keeps WiFi off while USB is in use (`usbInUse()` in `firmware/src/net.h`) and relies on it turning false. After a crash of the viewer, WiFi would stay off until the board is unplugged. (Read in the source of 3.3.12, not tried on a board.)

## Tests

`tools/test_desktop.sh <gui folder>` runs the USB driver against simulated boards (among them a XIAO whose processor is slowed down by a host that asks all the time), compares the engine with the Python modules on the same data (samples, filters, dropouts, pulses, noise density, Allan deviation), records from an emulated board over WiFi and USB with interruptions and compares the files with what the board sampled, publishes through a real pyleco Coordinator and proxy server, saves to a storage that fails at random and to a folder that is missing for a while, and opens a file of 10 million samples.

## Licence

MIT, see [LICENSE](../LICENSE). The Barlow fonts are under the SIL Open Font License 1.1 (`app/src/main/assets/www/fonts/OFL.txt`), the Kotlin library in the APK under the Apache License 2.0.
