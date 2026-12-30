// 1.3" OLED (SH1106, 128 x 64, I2C) on a Pico: SDA GP26, SCL GP27, address 0x3C (or 0x3D).
//
// Optional: it is looked for every 2 s, so it can be missing or plugged in later. It has its own
// bus (Wire1) and runs on the second core. A picture takes ~25 ms to send; the first core only
// adds up samples and hands over their mean twice a second, so the sampling is not held up.
// It also works without a PC: the firmware measures whenever it has power.
//
// What is shown: screen.h. The history is in RAM and starts again after a power cycle.
#pragma once
#include "net.h"
#include "platform.h"
#include "sensor.h"

#if defined(ARDUINO_ARCH_RP2040)
#include <pico/mutex.h>

#include "screen.h"

namespace display {

constexpr uint8_t SDA_PIN = 26, SCL_PIN = 27;
constexpr uint32_t PERIOD_MS = 500, RETRY_MS = 2000;
constexpr uint8_t CONTRAST = 0x80;  // 0..255; lower = the pixels age more slowly
constexpr uint8_t COLUMN0 = 2;      // the SH1106 has 132 columns, the panel shows 2..129
constexpr bool UPSIDE_DOWN = false; // true if the picture is upside down in your case

// ---- shared between the cores, only touched while holding `lock` ----
struct Shared {
  Reading reading;
  uint32_t id = 0;       // which sensor the reading is from
  uint32_t serial = 0;   // counts the readings
  uint8_t addr = 0;      // display address, 0 = none found
  uint8_t page[Canvas::H / 8][Canvas::W] = {};  // the last picture
};
static Shared shared;
auto_init_mutex(lock);

// ---- first core ----
static int64_t sumP = 0, sumT = 0;
static uint32_t count = 0;

inline void add(const Sample &s) {
  sumP += s.p_raw;
  sumT += s.T_raw;
  count++;
}

// Call often. `sensor` is null while there is none; `id` changes with the sensor in use.
inline void handOver(const Sensor *sensor, uint32_t id) {
  static uint32_t last = 0, lastId = 0;
  if (id != lastId) {  // the sums belong to another sensor, maybe with another LSB
    sumP = sumT = 0;
    count = 0;
    lastId = id;
  }
  if (millis() - last < PERIOD_MS || (sensor && !count)) return;
  last = millis();
  Reading r;
  if (sensor) {
    r.ok = true;
    r.pa = (float)((double)sumP / count * sensor->pLsb());
    r.degC = (float)((double)sumT / count * sensor->tLsb());
  }
  sumP = sumT = 0;
  count = 0;
  mutex_enter_blocking(&lock);
  shared.reading = r;
  if (sensor) shared.id = id;
  shared.serial++;
  mutex_exit(&lock);
}

// "#SCREEN <address or none> <1024 bytes as hex: 8 pages of 128 columns, lowest bit on top>"
inline void dump() {
  static Shared copy;
  mutex_enter_blocking(&lock);
  copy = shared;
  mutex_exit(&lock);
  if (copy.addr) Serial.printf("#SCREEN 0x%02X ", copy.addr);
  else Serial.print("#SCREEN none ");
  static const char HEX_DIGITS[] = "0123456789ABCDEF";
  char s[2 * Canvas::W + 1];
  for (auto &page : copy.page) {
    char *o = s;
    for (uint8_t b : page) *o++ = HEX_DIGITS[b >> 4], *o++ = HEX_DIGITS[b & 15];
    *o = 0;
    Serial.print(s);
  }
  Serial.println();
}

// ---- second core (no printf here, see screen.h) ----
static uint8_t addr = 0;

static bool commands(const uint8_t *c, size_t n) {
  Wire1.beginTransmission(addr);
  Wire1.write((uint8_t)0x00);
  Wire1.write(c, n);
  return Wire1.endTransmission() == 0;
}

static bool sendPicture(const Canvas &c) {
  for (uint8_t p = 0; p < Canvas::H / 8; p++) {
    const uint8_t pos[] = {(uint8_t)(0xB0 | p), (uint8_t)(COLUMN0 & 15), (uint8_t)(0x10 | COLUMN0 >> 4)};
    if (!commands(pos, sizeof(pos))) return false;
    Wire1.beginTransmission(addr);
    Wire1.write((uint8_t)0x40);
    Wire1.write(c.page[p], Canvas::W);
    if (Wire1.endTransmission() != 0) return false;
  }
  return true;
}

static bool start(const Canvas &first) {
  static const uint8_t INIT[] = {
      0xAE,              // off
      0xD5, 0x80,        // clock
      0xA8, 0x3F,        // 64 lines
      0xD3, 0x00, 0x40,  // no vertical offset, start line 0
      0xAD, 0x8B, 0x33,  // built-in voltage converter on, 9 V
      UPSIDE_DOWN ? 0xA0 : 0xA1, UPSIDE_DOWN ? 0xC0 : 0xC8,
      0xDA, 0x12,        // COM pins
      0x81, CONTRAST,
      0xD9, 0x1F, 0xDB, 0x40,  // pre-charge, VCOMH
      0xA4, 0xA6};       // show RAM, not inverted
  static const uint8_t ON[] = {0xAF};
  for (uint8_t a : {0x3C, 0x3D}) {
    addr = a;
    // picture first, so that no random pixels light up
    if (commands(INIT, sizeof(INIT)) && sendPicture(first) && commands(ON, sizeof(ON))) return true;
  }
  addr = 0;
  return false;
}

inline void setup() {
  Wire1.setSDA(SDA_PIN);
  Wire1.setSCL(SCL_PIN);
  Wire1.setTimeout(25, true);
  Wire1.setClock(400000);
  Wire1.begin();
  delay(100);  // the display needs a moment after power-up
}

inline void loop() {
  static PressureTrend trend;
  static Canvas canvas;
  static uint32_t serial = 0, id = 0, lastTry = 0;
  static bool tried = false;

  mutex_enter_blocking(&lock);
  Reading r = shared.reading;
  uint32_t newId = shared.id, newSerial = shared.serial;
  mutex_exit(&lock);
  if (newSerial == serial) {
    delay(5);
    return;
  }
  serial = newSerial;
  uint32_t now = millis();
  if (newId != id) {  // another sensor: its offset would look like a change of the weather
    id = newId;
    trend.clear();
  }
  if (r.ok) trend.add(r.pa, now);
  else trend.tick(now);
  drawScreen(canvas, r, trend);

  if (addr) {
    if (!sendPicture(canvas)) addr = 0;  // unplugged
  } else if (!tried || now - lastTry >= RETRY_MS) {
    tried = true;
    lastTry = now;
    start(canvas);
  }
  mutex_enter_blocking(&lock);
  shared.addr = addr;
  memcpy(shared.page, canvas.page, sizeof(canvas.page));
  mutex_exit(&lock);
}

}  // namespace display

// arduino-pico runs these on the second core.
void setup1() { display::setup(); }
void loop1() { display::loop(); }

#else  // no display on this board

namespace display {
inline void add(const Sample &) {}
inline void handOver(const Sensor *, uint32_t) {}
inline void dump() { out.println("#ERR no display support on this board"); }
}  // namespace display

#endif
