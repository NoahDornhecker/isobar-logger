// How often does the BMP581 driver use the bus in continuous mode, and does it miss a sample?
// Also long after power-up, when micros() is above 2^31 or about to wrap.
#define CORE_TEENSY 1  // the plainest part of platform.h
#include "bmp581.h"

double nowUs = 0;

// A BMP581 on I2C. Conversions finish every `conv` us; reading the status clears the flag.
struct FakeSensor : Bus {
  double hz, conv, started = -1;
  long long last = -1;
  long transfers = 0, overwritten = 0;
  FakeSensor(double hz_, double conv_) : hz(hz_), conv(conv_) {}
  void begin() override {}
  bool isSPI() const override { return false; }
  void describe(char *, size_t) const override {}
  void bits(int n) {
    nowUs += n / hz * 1e6 + 6;
    transfers++;
  }
  bool read(uint8_t reg, uint8_t *buf, size_t n) override {
    bits(9 * (3 + (int)n) + 3);
    memset(buf, 0, n);
    if (reg == 0x01) buf[0] = 0x50;  // chip ID
    if (reg == 0x28) buf[0] = 0x02;  // NVM ready
    if (reg == 0x27) {
      const long long done = started < 0 ? -1 : (long long)((nowUs - started) / conv) - 1;
      if (started < 0) buf[0] = 0x10;  // power-on reset
      else if (done > last) {
        if (last >= 0) overwritten += done - last - 1;
        last = done;
        buf[0] = 0x01;  // data ready
      }
    }
    return true;
  }
  bool write(uint8_t reg, uint8_t value) override {
    bits(28);
    if (reg == 0x37 && (value & 3) == 3) started = nowUs;  // continuous mode
    return true;
  }
};

int main() {
  bool good = true;
  for (double start : {0.0, 2300e6, 4290e6})  // us since power-up
    for (double hz : {1e6, 4e5})
      for (double conv : {1950.0, 2030.0}) {
        nowUs = start;
        FakeSensor bus(hz, conv);
        BMP581Sensor sensor(bus);
        Config cfg;
        char err[100] = "";
        if (!sensor.begin(cfg, err, sizeof(err))) {
          printf("begin: %s\n", err);
          return 1;
        }
        const double t0 = nowUs;
        const long before = bus.transfers;
        double first = 1e9;
        long samples = 0;
        Sample s;
        while (nowUs - t0 < 60e6) {
          nowUs += 1;
          if (sensor.poll(s) && !samples++) first = nowUs - t0;
        }
        const double each = double(bus.transfers - before) / max(samples, 1L);
        const bool ok = samples > 0.99 * 60e6 / conv && each < 15 && !bus.overwritten && first < 10e3;
        good &= ok;
        printf("%-4s %4.0f s after power-up, %4.0f kHz, %.0f us: %5.1f transfers per sample, %ld samples, %ld overwritten\n",
               ok ? "ok" : "FAIL", start / 1e6, hz / 1e3, conv, each, samples, bus.overwritten);
      }
  puts(good ? "ok" : "FAILED");
  return good ? 0 : 1;
}
