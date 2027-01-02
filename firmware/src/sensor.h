// Common sensor interface and acquisition scheduling.
//
// Two acquisition modes:
//   rate = 0 ("max"): the sensor runs as fast as its oversampling allows.
//                     BMP280/BME280: back-to-back forced conversions; BMP581: CONTINUOUS mode.
//   rate > 0        : software-timed FORCED conversions on an absolute schedule
//                     (t_n = t_0 + n / rate, so no drift). If the conversion time
//                     is longer than 1/rate, the sensor simply runs at max speed.
//
// Timestamps are always the moment the microcontroller sees the end of the conversion
// (latency <= one status poll: ~40 us on I2C @ 1 MHz, ~3 us on SPI).
#pragma once
#include "bus.h"
#include "sample.h"

struct Config {
  enum SensorType : uint8_t { AUTO = 0, BMP280 = 1, BMP581 = 2, BME280 = 3, OFF = 4 };
  uint8_t sensor = AUTO;
  bool spi = false;
  uint8_t addr = 0;  // I2C address, 0 = try both addresses of the sensor
  uint8_t cs = 10;
  uint32_t clk = 0;  // bus clock in Hz, 0 = default (I2C 1 MHz, SPI 10/12 MHz)
  uint8_t osr_p = 1;
  uint8_t osr_t = 1;
  uint8_t osr_h = 1; // BME280 humidity oversampling, 0 = humidity off
  uint8_t iir = 0;   // filter coefficient, 0 = off
  float rate = 0.0f; // Hz, 0 = max
};

// Largest valid entry in `opts` (ascending) that is <= v, or opts[0].
inline uint8_t snapDown(uint8_t v, const uint8_t *opts, uint8_t n, uint8_t *index = nullptr) {
  uint8_t k = 0;
  for (uint8_t i = 0; i < n; i++)
    if (opts[i] <= v) k = i;
  if (index) *index = k;
  return opts[k];
}

class Sensor {
 public:
  explicit Sensor(Bus &bus) : bus_(bus) {}
  virtual ~Sensor() = default;

  virtual const char *name() const = 0;
  virtual double pLsb() const = 0;
  virtual double tLsb() const = 0;
  virtual double hLsb() const { return 0.0; }
  virtual bool hasHumidity() const { return false; }  // H_raw is valid and streamed
  virtual float convTimeMs() const = 0;  // typical, for the current settings

  // Probe chip ID on the current bus settings (no reset).
  virtual bool probe() = 0;

  // Reset + configure. `cfg` is adjusted to what was actually applied.
  bool begin(Config &cfg, char *err, size_t errlen) {
    ok_ = false;
    if (!configure(cfg, err, errlen)) return false;
    period_us_ = cfg.rate > 0 ? (uint32_t)(1e6f / cfg.rate + 0.5f) : 0;
    busy_ = false;
    tNext_ = tTrig_ = tNotYet_ = micros();
    ok_ = true;
    return true;
  }

  // Non-blocking. Returns true when a new sample is in `s`.
  bool poll(Sample &s) {
    if (!ok_) return false;
    if (period_us_ == 0 && hasFreeRun()) {
      if (quietUs()) return false;  // not due yet: leave the bus alone
      const uint32_t asked = micros();
      if (!pollFreeRun(s)) {
        tNotYet_ = asked;
        return false;
      }
      // tTrig_: the earliest time this sample can have been ready, for quietUs(). It counts from there
      // and not from the read, so that the board catches up after it came late.
      const uint32_t conv = (uint32_t)(1000.0f * convTimeMs());
      uint32_t ready = tTrig_ + conv - conv / 20;
      if ((int32_t)(tNotYet_ - ready) > 0) ready = tNotYet_;
      const int32_t late = (int32_t)(s.t_us - ready);
      tTrig_ = s.t_us - (late > 0 ? min((uint32_t)late, conv) : 0);
      return true;
    }

    uint32_t now = micros();
    if (!busy_) {
      if (period_us_ && (int32_t)(now - tNext_) < 0) return false;
      if (!trigger()) {
        errors_++;
        return false;
      }
      tTrig_ = now;
      busy_ = true;
      if (period_us_) {
        tNext_ += period_us_;
        // Fell behind by more than one period (rate > max rate): don't build a backlog.
        if ((int32_t)(now - tNext_) > (int32_t)period_us_) tNext_ = now;
      }
      return false;
    }
    uint32_t el = now - tTrig_;
    if (el < minWait_us_) return false;
    if (el > timeout_us_) {
      errors_++;
      busy_ = false;
      return false;
    }
    if (!conversionDone()) return false;
    uint32_t tDone = micros();
    const bool first = TRIGGER_BEFORE_READ && keepsResult() && period_us_ == 0;
    busy_ = first && trigger();
    bool good = readData(s);
    if (period_us_ == 0 && !first) busy_ = trigger();  // max rate: start the next conversion right away
    if (busy_) tTrig_ = tDone;
    if (!good) {
      errors_++;
      return false;
    }
    s.t_us = tDone;
    return true;
  }

  void restart() {
    busy_ = false;
    tNext_ = micros();
    onRestart();
  }

  // How long this sensor needs no attention, in microseconds (0: poll it now).
  uint32_t quietUs() const {
    const uint32_t now = micros();
    // Free running, the next sample is due one conversion after the last (up to 5 % earlier). Asking for
    // it takes up to 0.25 ms. If that ends later than the sensor is ready, each round slips a little
    // and every now and then a sample is overwritten unread, without a visible gap.
    if (period_us_ == 0 && hasFreeRun()) {
      // Unsigned: the last sample can be long ago, if a PC that does not read has held up the loop.
      const uint32_t el = now - tTrig_, quiet = (uint32_t)(780.0f * convTimeMs());
      return el < quiet ? quiet - el : 0;
    }
    if (busy_) {
      const uint32_t el = now - tTrig_;
      return el < minWait_us_ ? minWait_us_ - el : 0;
    }
    const int32_t left = period_us_ ? (int32_t)(tNext_ - now) : 0;
    return left > 0 ? (uint32_t)left : 0;
  }

  uint8_t chipId() const { return chipId_; }
  uint32_t errors() const { return errors_; }
  bool ok() const { return ok_; }
  const char *modeName() const {
    return period_us_ ? "forced-timed" : (hasFreeRun() ? "continuous" : "forced-b2b");
  }

 protected:
  virtual bool configure(Config &cfg, char *err, size_t errlen) = 0;
  virtual bool trigger() = 0;           // start one forced conversion
  virtual bool keepsResult() const { return false; }  // the last result stays readable during a conversion
  virtual bool conversionDone() = 0;    // poll status
  virtual bool readData(Sample &s) = 0; // fill p_raw, T_raw (and H_raw)
  virtual bool hasFreeRun() const { return false; }
  virtual bool pollFreeRun(Sample &) { return false; }
  virtual void onRestart() {}

  void setTiming(float convMs) {
    minWait_us_ = (uint32_t)(convMs * 800.0f);       // 80 % of typical
    timeout_us_ = (uint32_t)(convMs * 2500.0f) + 5000;  // generous
  }

  static bool fail(char *err, size_t len, const char *msg) {
    snprintf(err, len, "%s", msg);
    return false;
  }

  Bus &bus_;
  uint8_t chipId_ = 0;
  uint32_t errors_ = 0;

 private:
  bool ok_ = false;
  bool busy_ = false;
  uint32_t tNotYet_ = 0;  // free running: last time the sample was not ready
  uint32_t period_us_ = 0;
  uint32_t tNext_ = 0;
  uint32_t tTrig_ = 0;
  uint32_t minWait_us_ = 0;
  uint32_t timeout_us_ = 50000;
};
