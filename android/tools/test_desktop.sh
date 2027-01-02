#!/bin/bash
# Runs the app's engine on this computer and tests it against the desktop viewer and an emulated board.
#
#   sudo apt install kotlin libandroid-23-java default-jdk-headless
#   pip install numpy scipy pandas PyQt6 qtpy pyqtgraph pyserial pyleco
#   tools/test_desktop.sh <gui folder of the desktop viewer>
#
# To try the user interface in a browser afterwards (http://localhost:8123):
#   java -cp build/desktop/core.jar:build/desktop/desktop.jar:/usr/share/java/kotlin-stdlib.jar DesktopKt
set -euo pipefail
GUI=$(realpath "$1")
cd "$(dirname "$0")/.."
B=build/desktop
STD=/usr/share/java/kotlin-stdlib.jar
CP=$B/core.jar:$B/desktop.jar:$STD
S=app/src/main/java/isobarlogger
mkdir -p $B/usb
kt() { kotlinc "$@" > $B/kotlinc.txt 2>&1 || { cat $B/kotlinc.txt; exit 1; }; }
kt -no-jdk -classpath /usr/share/java/com.android.android-23.jar $S/core/*.kt -d $B/core.jar
kt -classpath $B/core.jar desktop/*.kt -d $B/desktop.jar
javac -nowarn -d $B/usb desktop/usb-fake/android/hardware/usb/*.java
kt -classpath $B/usb:$B/core.jar $S/viewer/UsbLink.kt desktop/usb-fake/UsbTest.kt -d $B/usb.jar
# every test runs, also after one has failed
bad=0
run() { echo "== $1"; shift; "$@" || bad=1; }
run "USB driver"            java -cp $B/usb:$B/usb.jar:$B/core.jar:$STD UsbTestKt
run "numbers"               python3 desktop/test_parity.py "$GUI" $CP
run "WiFi, USB, recording"  python3 desktop/test_links.py "$GUI" $CP
run "LECO"                  python3 desktop/test_leco.py $CP
run "auto-save on a failing storage" java -Xmx1g -cp $CP FaultsKt
run "files (4 minutes)"     python3 desktop/test_files.py "$GUI" $CP
exit $bad
