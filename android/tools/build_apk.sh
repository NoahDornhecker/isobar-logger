#!/bin/bash
# Builds the APK with the Android tools from Ubuntu's own packages, without Android Studio and Google's SDK:
#
#   sudo apt install aapt apksigner zipalign dalvik-exchange libandroid-23-java android-framework-res kotlin libasm-java default-jdk-headless
#   tools/build_apk.sh            -> build/IsobarLogger.apk
#
# With Android Studio, open the project folder instead (see README.md).
set -euo pipefail
cd "$(dirname "$0")/.."
VERSION_CODE=3
VERSION_NAME=1.2
J=/usr/share/java
B=build/apk
SRC=app/src/main
rm -rf $B && mkdir -p $B

# Android's API 23 with the declarations of the newer methods that the app uses
java -cp $J/asm.jar tools/ApiStubs.java $J/com.android.android-23.jar $B/android.jar

# resources and manifest; the package name comes from app/build.gradle.kts in the other build
sed 's/<manifest /<manifest package="isobarlogger.viewer" /' $SRC/AndroidManifest.xml > $B/AndroidManifest.xml
aapt package -f -m -J $B -M $B/AndroidManifest.xml -S $SRC/res -A $SRC/assets -0 ttf \
  -I /usr/share/android-framework-res/framework-res.apk --min-sdk-version 26 --target-sdk-version 34 \
  --version-code $VERSION_CODE --version-name $VERSION_NAME -F $B/unsigned.apk

javac -nowarn --release 8 -d $B/r $B/isobarlogger/viewer/R.java 2>&1 | grep -v -i -E "warning|picked up" || true
kotlinc -no-jdk -jvm-target 1.8 -classpath $B/android.jar:$B/r $SRC/java/isobarlogger/*/*.kt -d $B/classes.jar > $B/kotlinc.txt 2>&1 || { grep -A2 error: $B/kotlinc.txt; exit 1; }
dalvik-exchange --dex --min-sdk-version=26 --output=$B/classes.dex $B/classes.jar $B/r $J/kotlin-stdlib.jar
(cd $B && aapt add unsigned.apk classes.dex > /dev/null)
zipalign -f -p 4 $B/unsigned.apk $B/aligned.apk
# The key of the published app is not in the repository: KEYSTORE=<file> KEYSTORE_PASS=<password> tools/build_apk.sh uses it.
# Without them a throwaway key is made; such a build cannot be installed over the published app.
if [ -z "${KEYSTORE:-}" ]; then
  KEYSTORE=build/test.jks; export KEYSTORE_PASS=testkey
  [ -f $KEYSTORE ] || keytool -genkeypair -keystore $KEYSTORE -storepass $KEYSTORE_PASS -alias test -keyalg RSA -keysize 3072 -validity 20000 -dname "CN=Isobar Logger test build"
fi
export KEYSTORE_PASS
apksigner sign --ks "$KEYSTORE" --ks-pass env:KEYSTORE_PASS --out build/IsobarLogger.apk $B/aligned.apk
apksigner verify --min-sdk-version 26 build/IsobarLogger.apk && ls -l build/IsobarLogger.apk
