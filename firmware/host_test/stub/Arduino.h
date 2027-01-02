// Just enough of Arduino, Wire and SPI to compile the sensor drivers on a PC. Time only moves when the test moves it.
#pragma once
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
using std::max;
using std::min;

extern double nowUs;
inline uint32_t micros() { return (uint32_t)(uint64_t)nowUs; }  // wraps like on a board
inline uint32_t millis() { return (uint32_t)(nowUs / 1000); }
inline void delay(uint32_t ms) { nowUs += ms * 1000.0; }

#define HIGH 1
#define LOW 0
#define OUTPUT 1
#define LED_BUILTIN 13
#define MSBFIRST 1
#define SPI_MODE0 0
inline void pinMode(int, int) {}
inline void digitalWriteFast(int, int) {}
inline void digitalToggleFast(int) {}

struct FakeSerial { void begin(int) {} };
static FakeSerial Serial;

struct TwoWire {
  void begin() {}
  void setClock(uint32_t) {}
  void beginTransmission(int) {}
  int write(int) { return 1; }
  int endTransmission(bool = true) { return 0; }
  int requestFrom(int, int n) { return n; }
  int read() { return 0; }
};
struct SPISettings {
  SPISettings() {}
  SPISettings(uint32_t, int, int) {}
};
struct SPIClass {
  void begin() {}
  void beginTransaction(SPISettings) {}
  void endTransaction() {}
  uint8_t transfer(uint8_t) { return 0; }
};
