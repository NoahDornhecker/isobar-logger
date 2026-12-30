// BMP581 driver (BST-BMP581-DS004).
//
// Max rate (rate = 0): CONTINUOUS mode, rate set by the conversion time.
// Set rate          : software-timed FORCED conversions.
//
// Settings: osr_p, osr_t in {1,...,128}; IIR coefficient in {0,1,3,7,15,31,63,127}.
// With the IIR on, the data registers return the filtered values
// (shdw_sel_iir_p/t = 1). In forced mode the filter is not flushed between
// conversions (iir_flush_forced_en = 0).
// Conversion time = t_p(osr_p) + t_t(osr_t), from the datasheet spec table;
// e.g. x1/x1 = 2.0 ms -> 498 Hz (Table 9).
//
// Data-ready is polled from INT_STATUS (read-to-clear), so the INT pin is optional.
// Output: p in 1/64 Pa, T in 1/65536 degC (the sensor's compensated registers).
#pragma once
#include "sensor.h"

class BMP581Sensor : public Sensor {
 public:
  using Sensor::Sensor;

  const char *name() const override { return "BMP581"; }
  double pLsb() const override { return 1.0 / 64.0; }
  double tLsb() const override { return 1.0 / 65536.0; }
  float convTimeMs() const override { return conv_ms_; }

  bool probe() override {
    uint8_t id = 0;
    if (bus_.isSPI()) bus_.read8(REG_CHIP_ID, id);
    return bus_.read8(REG_CHIP_ID, id) && (id == 0x50 || id == 0x51);
  }

 protected:
  bool configure(Config &cfg, char *err, size_t errlen) override {
    uint8_t v = 0;
    if (bus_.isSPI()) bus_.read8(REG_CHIP_ID, v);  // dummy read switches to SPI
    if (!bus_.write(REG_CMD, 0xB6)) return fail(err, errlen, "BMP581: no ACK on soft reset");
    delay(3);
    if (bus_.isSPI()) bus_.read8(REG_CHIP_ID, v);
    if (!bus_.read8(REG_CHIP_ID, v)) return fail(err, errlen, "BMP581: read CHIP_ID failed");
    chipId_ = v;
    if (v != 0x50 && v != 0x51) {
      snprintf(err, errlen, "BMP581: unexpected chip id 0x%02X (BMP581=0x50, BMP585=0x51)", v);
      return false;
    }
    if (!bus_.read8(REG_STATUS, v)) return fail(err, errlen, "BMP581: read STATUS failed");
    if (!(v & 0x02) || (v & 0x04)) {
      snprintf(err, errlen, "BMP581: NVM not ready / error (STATUS=0x%02X)", v);
      return false;
    }
    bus_.read8(REG_INT_STATUS, v);  // clears POR flag
    if (!(v & 0x10)) return fail(err, errlen, "BMP581: POR/soft-reset flag not set");

    // Standby with deep standby disabled (required for IIR), then configure.
    bus_.write(REG_ODR_CONFIG, DEEP_DIS | MODE_STANDBY);
    delay(3);

    static const uint8_t OSR[] = {1, 2, 4, 8, 16, 32, 64, 128};
    static const uint8_t IIR[] = {0, 1, 3, 7, 15, 31, 63, 127};
    uint8_t ip, it, ii;
    cfg.osr_p = snapDown(cfg.osr_p, OSR, 8, &ip);
    cfg.osr_t = snapDown(cfg.osr_t, OSR, 8, &it);
    cfg.iir = snapDown(cfg.iir, IIR, 8, &ii);

    uint8_t dsp = 0;
    bus_.read8(REG_DSP_CONFIG, dsp);
    dsp &= ~(SHDW_IIR_T | SHDW_IIR_P | IIR_FLUSH_FORCED);
    if (ii) dsp |= SHDW_IIR_T | SHDW_IIR_P;
    bus_.write(REG_DSP_CONFIG, dsp);
    bus_.write(REG_DSP_IIR, (uint8_t)((ii << 3) | ii));  // same coefficient for P and T
    bus_.write(REG_OSR_CONFIG, (uint8_t)(PRESS_EN | (ip << 3) | it));

    uint8_t ic = 0;
    bus_.read8(REG_INT_CONFIG, ic);
    bus_.write(REG_INT_CONFIG, (uint8_t)((ic & 0xF0) | INT_EN | INT_POL_HIGH));  // pulsed, push-pull
    bus_.write(REG_INT_SOURCE, 0x01);                                            // data ready

    static const float TP[] = {1.0f, 1.7f, 2.9f, 5.4f, 10.4f, 20.4f, 40.4f, 80.4f};
    static const float TT[] = {1.0f, 1.1f, 1.5f, 2.1f, 3.3f, 5.8f, 10.8f, 20.8f};
    conv_ms_ = TP[ip] + TT[it];
    setTiming(conv_ms_);

    freeRun_ = cfg.rate <= 0;
    if (freeRun_) bus_.write(REG_ODR_CONFIG, DEEP_DIS | MODE_CONTINUOUS);
    bus_.read8(REG_INT_STATUS, v);  // clear stale flags
    return true;
  }

  bool hasFreeRun() const override { return freeRun_; }

  bool pollFreeRun(Sample &s) override {
    uint8_t st;
    if (!bus_.read8(REG_INT_STATUS, st) || !(st & 0x01)) return false;
    uint32_t t = micros();
    if (!readData(s)) {
      errors_++;
      return false;
    }
    s.t_us = t;
    return true;
  }

  bool trigger() override { return bus_.write(REG_ODR_CONFIG, DEEP_DIS | MODE_FORCED); }

  bool conversionDone() override {
    uint8_t st;
    return bus_.read8(REG_INT_STATUS, st) && (st & 0x01);
  }

  bool readData(Sample &s) override {
    uint8_t d[6];  // T xlsb, lsb, msb, P xlsb, lsb, msb
    if (!bus_.read(REG_TEMP_XLSB, d, 6)) return false;
    s.T_raw = (int32_t)(((uint32_t)d[2] << 24) | ((uint32_t)d[1] << 16) | ((uint32_t)d[0] << 8)) >> 8;
    s.p_raw = (int32_t)(((uint32_t)d[5] << 16) | ((uint32_t)d[4] << 8) | d[3]);
    return true;
  }

  void onRestart() override {
    uint8_t v;
    bus_.read8(REG_INT_STATUS, v);
  }

 private:
  static constexpr uint8_t REG_CHIP_ID = 0x01, REG_INT_CONFIG = 0x14, REG_INT_SOURCE = 0x15,
                           REG_TEMP_XLSB = 0x1D, REG_INT_STATUS = 0x27, REG_STATUS = 0x28,
                           REG_DSP_CONFIG = 0x30, REG_DSP_IIR = 0x31, REG_OSR_CONFIG = 0x36,
                           REG_ODR_CONFIG = 0x37, REG_CMD = 0x7E;
  static constexpr uint8_t DEEP_DIS = 0x80, MODE_STANDBY = 0x00, MODE_FORCED = 0x02,
                           MODE_CONTINUOUS = 0x03;
  static constexpr uint8_t PRESS_EN = 0x40, INT_EN = 0x08, INT_POL_HIGH = 0x02;
  static constexpr uint8_t SHDW_IIR_T = 0x08, SHDW_IIR_P = 0x20, IIR_FLUSH_FORCED = 0x04;

  float conv_ms_ = 2.0f;
  bool freeRun_ = true;
};
