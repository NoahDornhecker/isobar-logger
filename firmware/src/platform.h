// Board-specific bits: name, fast pin writes, LED toggle, bus pins, which pins may be a chip select.
// Everything else in the firmware is plain Arduino (Wire, SPI, Serial, micros()).
//
// Supported:
//   Teensy 4.1            (PJRC core)                I2C SDA 18 / SCL 19, SPI MOSI 11 / MISO 12 / SCK 13
//   Raspberry Pi Pico, W  (arduino-pico, RP2040)     I2C SDA GP16 / SCL GP17 (the case's perfboard, hardware/isobar-case) or
//                                                    SDA GP4 / SCL GP5, whichever has the sensor;
//                                                    SPI MOSI GP19 / MISO GP20 / SCK GP18
//   Raspberry Pi Pico 2, W (arduino-pico, RP2350)    same pins as the Pico
//   Seeed XIAO ESP32-C6   (arduino-esp32)            I2C SDA D4 = GPIO22 / SCL D5 = GPIO23 (hardware/isobar-micro),
//                                                    SPI MOSI D10 = GPIO18 / MISO D9 = GPIO20 / SCK D8 = GPIO19;
//                                                    also sends over WiFi (net.h)
// Chip selects are ordinary GPIOs on all boards (defaults 10 and 9).
#pragma once
#include <Arduino.h>
#include <SPI.h>
#include <Wire.h>

#if defined(CORE_TEENSY)
#define LOGGER_BOARD "teensy41"

static inline void pinWriteFast(uint8_t pin, uint8_t v) { digitalWriteFast(pin, v); }
static inline void ledToggle() { digitalToggleFast(LED_BUILTIN); }
static inline void ledOff() {}
static inline void setupSerial() { Serial.begin(0); }
static inline void rest(uint32_t) {}
static inline void setClock(bool) {}
static constexpr bool STAY_IN_LOOP = false;
static constexpr bool TRIGGER_BEFORE_READ = false;
static constexpr uint32_t I2C_DEFAULT_HZ = 1000000, I2C_MAX_HZ = 0;  // 0: no limit of the board

// The I2C pins are fixed: one pair.
static constexpr uint8_t I2C_PAIRS = 1;
static inline void setupPins() {}
static inline void nextI2CPair() {}
static inline void setI2CTimeout(uint32_t) {}
static inline bool i2cWasStuck() { return false; }
static inline void describeI2CPins(char *out, size_t len) { if (len) out[0] = 0; }

// Pins on the board (0..41 at the edges, 42..54 on the bottom pads), minus the I2C / SPI lines.
static inline bool csPinValid(uint8_t pin) {
  return pin <= 54 && pin != 11 && pin != 12 && pin != 13 && pin != 18 && pin != 19;
}

#elif defined(ARDUINO_ARCH_RP2040)  // also set for the RP2350 (Pico 2) by arduino-pico
#include <hardware/gpio.h>
#if PICO_RP2350
#define LOGGER_BOARD "pico2"
#else
#define LOGGER_BOARD "pico"
#endif

static inline void pinWriteFast(uint8_t pin, uint8_t v) { gpio_put(pin, v); }  // CS: plain SIO pin
static inline void ledToggle() {
  static bool on = false;
  on = !on;
  digitalWrite(LED_BUILTIN, on);  // on the Pico W the LED sits on the wireless chip; digitalWrite handles it
}

static inline void ledOff() {}
static inline void setupSerial() { Serial.begin(0); }
static inline void rest(uint32_t) {}
static inline void setClock(bool) {}
static constexpr bool STAY_IN_LOOP = false;
static constexpr bool TRIGGER_BEFORE_READ = false;
static constexpr uint32_t I2C_DEFAULT_HZ = 1000000, I2C_MAX_HZ = 0;  // 0: no limit of the board

// I2C0 can sit on several pin pairs, but only on one at a time. The first pair is tried first.
struct I2CPins { uint8_t sda, scl; };
static constexpr I2CPins I2C_PINS[] = {{16, 17}, {4, 5}};
static constexpr uint8_t I2C_PAIRS = sizeof(I2C_PINS) / sizeof(I2C_PINS[0]);
static uint8_t i2cPair = 0;

// Now and then a transfer hangs (seen every ~15 min at 1 MHz), and samples are missing until the
// timeout ends it. So wait only 2 ms longer than the longest transfer (32 bytes, ~320 bits) takes;
// the core's default is 1 s without recovery.
static inline void setI2CTimeout(uint32_t hz) { Wire.setTimeout(2 + 320000 / (hz ? hz : 1), true); }

// Before the first Wire.begin() / SPI.begin(). SPI MISO is not on its default GP16: I2C uses that.
static inline void setupPins() {
  Wire.setSDA(I2C_PINS[0].sda);
  Wire.setSCL(I2C_PINS[0].scl);
  SPI.setRX(20);
  // A Pico that was reset in the middle of a read (e.g. by an upload) leaves the sensor
  // holding SDA low until it is clocked on. On a timeout Wire then clocks it free and starts over.
  setI2CTimeout(1000000);
}

// True once after a transfer timed out, i.e. after Wire has tried to free the bus.
static inline bool i2cWasStuck() {
  bool stuck = Wire.getTimeoutFlag();
  Wire.clearTimeoutFlag();
  return stuck;
}

// Move Wire to the next pin pair. Only while no sensor is running on I2C; begin() must follow.
static inline void nextI2CPair() {
  Wire.end();  // releases the old pins (inputs)
  i2cPair = (i2cPair + 1) % I2C_PAIRS;
  Wire.setSDA(I2C_PINS[i2cPair].sda);
  Wire.setSCL(I2C_PINS[i2cPair].scl);
}

static inline void describeI2CPins(char *out, size_t len) {
  snprintf(out, len, " sda=%u scl=%u", I2C_PINS[i2cPair].sda, I2C_PINS[i2cPair].scl);
}

// Header pins GP0..GP22 and GP26..GP28 (GP23..25 are board-internal), minus I2C GP4/GP5/GP16/GP17,
// SPI GP18/GP19/GP20 and the display GP26/GP27 (display.h).
static inline bool csPinValid(uint8_t pin) {
  if (pin > 28 || (pin >= 23 && pin <= 25)) return false;
  return pin != 4 && pin != 5 && !(pin >= 16 && pin <= 20) && pin != 26 && pin != 27;
}

#elif defined(CONFIG_IDF_TARGET_ESP32C6)
#define LOGGER_BOARD "xiao_c6"
#ifndef LOGGER_WIFI
#error "Build this board with -DLOGGER_WIFI (see platformio.ini)"
#endif
#include <esp_log.h>
#include <esp_timer.h>

static inline void pinWriteFast(uint8_t pin, uint8_t v) { digitalWrite(pin, v); }
static inline void ledToggle() {  // yellow LED on GPIO15, lights when low
  static bool on = false;
  on = !on;
  digitalWrite(LED_BUILTIN, on ? LOW : HIGH);
}
static inline void ledOff() { digitalWrite(LED_BUILTIN, HIGH); }

static inline void setupSerial() {
  Serial.setTxBufferSize(8192);  // before begin(); ~0.4 s of samples
  Serial.setTxTimeoutMs(0);      // never wait for a PC that does not read, e.g. on a USB charger
  Serial.begin(0);
  Serial.setDebugOutput(false);         // only the protocol on this port
  esp_log_level_set("*", ESP_LOG_NONE);  // e.g. every I2C address without a sensor
}

// Sleep until shortly before something is due: time for the system's idle task, and less heat next to
// the sensor. A timer wakes the loop, because delay() only knows whole milliseconds.
static inline void rest(uint32_t us) {
  static esp_timer_handle_t timer = nullptr;
  static TaskHandle_t task = nullptr;
  if (us < 150) return;
  if (!timer) {
    task = xTaskGetCurrentTaskHandle();
    esp_timer_create_args_t a = {};
    a.callback = [](void *) { xTaskNotifyGive(task); };
    a.name = "rest";
    if (esp_timer_create(&a, &timer) != ESP_OK) {
      timer = nullptr;
      delay(1);
      return;
    }
  }
  ulTaskNotifyTake(pdTRUE, 0);  // a wake-up that came too late last time
  esp_timer_start_once(timer, min(us, (uint32_t)2000) - 50);  // at most 2 ms, commands may arrive
  ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(20));
}

// Half the clock is enough for one sensor without WiFi, and cooler.
static inline void setClock(bool full) {
  static bool now = true;
  if (full != now) setCpuFrequencyMhz(full ? 160 : 80);
  now = full;
}

// The Arduino core pauses for 5 ms every 2 s between two calls of loop(), which would cost two
// samples of a BMP581 each time. So loop() does not return on this board.
static constexpr bool STAY_IN_LOOP = true;

// At 400 kHz reading a result takes 0.3 ms. Start the next conversion first, so the sensor does not
// wait for it (sensors that allow it, see keepsResult()).
static constexpr bool TRIGGER_BEFORE_READ = true;

// The chip is specified for 400 kHz, and up to 800 kHz with strong pull-ups.
static constexpr uint32_t I2C_DEFAULT_HZ = 400000, I2C_MAX_HZ = 800000;

// The I2C pins are fixed: one pair.
static constexpr uint8_t I2C_PAIRS = 1;
static inline void nextI2CPair() {}
static inline void setI2CTimeout(uint32_t) { Wire.setTimeOut(10); }  // ms; the longest transfer takes 1 ms
static inline bool i2cWasStuck() { return false; }
static inline void describeI2CPins(char *out, size_t len) { if (len) out[0] = 0; }

// A board that was reset in the middle of a read leaves the sensor holding SDA low: clock it free.
static inline void setupPins() {
  pinMode(SDA, INPUT_PULLUP);
  pinMode(SCL, OUTPUT_OPEN_DRAIN);
  digitalWrite(SCL, HIGH);
  delayMicroseconds(10);
  for (uint8_t i = 0; i < 9 && digitalRead(SDA) == LOW; i++) {
    digitalWrite(SCL, LOW);
    delayMicroseconds(5);
    digitalWrite(SCL, HIGH);
    delayMicroseconds(5);
  }
}

// D0..D3 and D6, D7: what the XIAO has at its edge besides the I2C / SPI lines.
static inline bool csPinValid(uint8_t pin) {
  return pin <= 2 || pin == 16 || pin == 17 || pin == 21;
}

#else
#error "Unsupported board: add it to platform.h (pin writes, LED, valid chip selects)."
#endif
