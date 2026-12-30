// BMP280 (BST-BMP280-DS001) and BME280 (BST-BME280-DS002) driver.
//
// The BME280 is a BMP280 with an added humidity channel: same pressure and
// temperature registers, calibration and compensation, chip ID 0x60 instead of 0x58.
//
// Always uses FORCED mode, either back-to-back (max rate) or software-timed.
// Back-to-back forced is faster than NORMAL mode, which needs at least
// 0.5 ms standby per cycle.
//
// Settings: osr_p, osr_t in {1,2,4,8,16}; IIR coefficient in {0,2,4,8,16}.
// BME280 only: osr_h in {0 (humidity off),1,2,4,8,16}. The IIR does not act on humidity.
// Typical conversion time (datasheet ch. 9 / BME280 ch. 9.1):
//   1 + 2*osr_t + (2*osr_p + 0.5) [+ (2*osr_h + 0.5) if humidity is on] ms
// Output: p in 1/256 Pa (Bosch 64-bit compensation), T in 0.01 degC,
//         RH in 1/1024 %RH (Bosch 32-bit compensation).
#pragma once
#include "sensor.h"

class BMx280Sensor : public Sensor {
 public:
  BMx280Sensor(Bus &bus, bool bme) : Sensor(bus), bme_(bme) {}

  const char *name() const override { return bme_ ? "BME280" : "BMP280"; }
  double pLsb() const override { return 1.0 / 256.0; }
  double tLsb() const override { return 0.01; }
  double hLsb() const override { return bme_ ? 1.0 / 1024.0 : 0.0; }
  bool hasHumidity() const override { return bme_ && osrH_ > 0; }
  float convTimeMs() const override { return conv_ms_; }

  bool probe() override {
    uint8_t id = 0;
    if (bus_.isSPI()) bus_.read8(REG_ID, id);  // first CSB edge selects SPI
    return bus_.read8(REG_ID, id) && id == chipIdExpected();
  }

 protected:
  bool configure(Config &cfg, char *err, size_t errlen) override {
    uint8_t id = 0;
    if (bus_.isSPI()) bus_.read8(REG_ID, id);
    if (!bus_.write(REG_RESET, 0xB6)) return failf(err, errlen, "no ACK on reset");
    delay(5);
    if (!bus_.read8(REG_ID, id)) return failf(err, errlen, "read ID failed");
    chipId_ = id;
    if (id != chipIdExpected()) {
      snprintf(err, errlen, "%s: unexpected chip id 0x%02X (BMP280=0x58, BME280=0x60)", name(), id);
      return false;
    }
    uint32_t t0 = millis();
    uint8_t st = 1;
    do {
      bus_.read8(REG_STATUS, st);
    } while ((st & 0x01) && millis() - t0 < 50);  // NVM copy

    uint8_t c[24];
    if (!bus_.read(REG_CALIB, c, sizeof(c))) return failf(err, errlen, "read calib failed");
    T1 = u16(c + 0);
    T2 = s16(c + 2);
    T3 = s16(c + 4);
    P1 = u16(c + 6);
    P2 = s16(c + 8);
    P3 = s16(c + 10);
    P4 = s16(c + 12);
    P5 = s16(c + 14);
    P6 = s16(c + 16);
    P7 = s16(c + 18);
    P8 = s16(c + 20);
    P9 = s16(c + 22);
    if (P1 == 0) return failf(err, errlen, "invalid calibration (dig_P1 == 0)");

    if (bme_) {
      uint8_t h1, h[7];
      if (!bus_.read8(REG_CALIB_H1, h1) || !bus_.read(REG_CALIB_H2, h, sizeof(h)))
        return failf(err, errlen, "read humidity calib failed");
      H1 = h1;
      H2 = s16(h + 0);
      H3 = h[2];
      H4 = (int16_t)(((int16_t)(int8_t)h[3] << 4) | (h[4] & 0x0F));
      H5 = (int16_t)(((int16_t)(int8_t)h[5] << 4) | (h[4] >> 4));
      H6 = (int8_t)h[6];
    }

    static const uint8_t OSR[] = {1, 2, 4, 8, 16};
    static const uint8_t OSR_H[] = {0, 1, 2, 4, 8, 16};
    static const uint8_t IIR[] = {0, 2, 4, 8, 16};
    uint8_t ip, it, ii, ih = 0;
    cfg.osr_p = snapDown(cfg.osr_p, OSR, 5, &ip);
    cfg.osr_t = snapDown(cfg.osr_t, OSR, 5, &it);
    cfg.iir = snapDown(cfg.iir, IIR, 5, &ii);
    if (bme_) cfg.osr_h = snapDown(cfg.osr_h, OSR_H, 6, &ih);
    else cfg.osr_h = 0;
    osrH_ = cfg.osr_h;
    ctrl_ = (uint8_t)(((it + 1) << 5) | ((ip + 1) << 2) | 0x01);  // forced
    // All writes in sleep mode. ctrl_hum only takes effect with the next ctrl_meas
    // write, which every trigger() does.
    if (bme_) bus_.write(REG_CTRL_HUM, ih);  // osrs_h code = index (0 = skipped)
    // config: t_sb = 0.5 ms (unused in forced), filter, no 3-wire SPI.
    bus_.write(REG_CONFIG, (uint8_t)(ii << 2));

    conv_ms_ = 1.0f + 2.0f * cfg.osr_t + 2.0f * cfg.osr_p + 0.5f;
    if (osrH_) conv_ms_ += 2.0f * osrH_ + 0.5f;
    setTiming(conv_ms_);
    return true;
  }

  bool trigger() override { return bus_.write(REG_CTRL, ctrl_); }
  bool keepsResult() const override { return true; }  // shadow registers, updated when a conversion ends

  bool conversionDone() override {
    uint8_t st;
    return bus_.read8(REG_STATUS, st) && !(st & 0x08);  // status.measuring
  }

  bool readData(Sample &s) override {
    uint8_t d[8];
    uint8_t n = hasHumidity() ? 8 : 6;  // burst read keeps p, T, H from one conversion
    if (!bus_.read(REG_DATA, d, n)) return false;
    int32_t adcP = ((int32_t)d[0] << 12) | ((int32_t)d[1] << 4) | (d[2] >> 4);
    int32_t adcT = ((int32_t)d[3] << 12) | ((int32_t)d[4] << 4) | (d[5] >> 4);
    s.T_raw = compT(adcT);  // sets tFine_, used by compP and compH
    s.p_raw = (int32_t)compP(adcP);
    s.H_raw = hasHumidity() ? (int32_t)compH(((int32_t)d[6] << 8) | d[7]) : 0;
    return true;
  }

 private:
  static constexpr uint8_t REG_CALIB = 0x88, REG_CALIB_H1 = 0xA1, REG_ID = 0xD0, REG_RESET = 0xE0,
                           REG_CALIB_H2 = 0xE1, REG_CTRL_HUM = 0xF2, REG_STATUS = 0xF3,
                           REG_CTRL = 0xF4, REG_CONFIG = 0xF5, REG_DATA = 0xF7;

  uint8_t chipIdExpected() const { return bme_ ? 0x60 : 0x58; }

  bool failf(char *err, size_t len, const char *msg) {
    snprintf(err, len, "%s: %s", name(), msg);
    return false;
  }

  static uint16_t u16(const uint8_t *b) { return (uint16_t)b[0] | ((uint16_t)b[1] << 8); }
  static int16_t s16(const uint8_t *b) { return (int16_t)u16(b); }

  // Bosch datasheet reference compensation (ch. 8.2), 64-bit pressure.
  int32_t compT(int32_t adc_T) {
    int32_t var1 = ((((adc_T >> 3) - ((int32_t)T1 << 1))) * ((int32_t)T2)) >> 11;
    int32_t var2 = (((((adc_T >> 4) - ((int32_t)T1)) * ((adc_T >> 4) - ((int32_t)T1))) >> 12) *
                    ((int32_t)T3)) >>
                   14;
    tFine_ = var1 + var2;
    return (tFine_ * 5 + 128) >> 8;
  }

  uint32_t compP(int32_t adc_P) {  // Q24.8 Pa
    int64_t var1 = ((int64_t)tFine_) - 128000;
    int64_t var2 = var1 * var1 * (int64_t)P6;
    var2 = var2 + ((var1 * (int64_t)P5) << 17);
    var2 = var2 + (((int64_t)P4) << 35);
    var1 = ((var1 * var1 * (int64_t)P3) >> 8) + ((var1 * (int64_t)P2) << 12);
    var1 = (((((int64_t)1) << 47) + var1)) * ((int64_t)P1) >> 33;
    if (var1 == 0) return 0;
    int64_t p = 1048576 - adc_P;
    p = (((p << 31) - var2) * 3125) / var1;
    var1 = (((int64_t)P9) * (p >> 13) * (p >> 13)) >> 25;
    var2 = (((int64_t)P8) * p) >> 19;
    p = ((p + var1 + var2) >> 8) + (((int64_t)P7) << 4);
    return (uint32_t)p;
  }

  // BME280 datasheet reference compensation (ch. 4.2.3), Q22.10 %RH.
  uint32_t compH(int32_t adc_H) {
    int32_t v = tFine_ - ((int32_t)76800);
    v = (((((adc_H << 14) - (((int32_t)H4) << 20) - (((int32_t)H5) * v)) + ((int32_t)16384)) >> 15) *
         (((((((v * ((int32_t)H6)) >> 10) * (((v * ((int32_t)H3)) >> 11) + ((int32_t)32768))) >> 10) +
            ((int32_t)2097152)) *
               ((int32_t)H2) +
           8192) >>
          14));
    v = (v - (((((v >> 15) * (v >> 15)) >> 7) * ((int32_t)H1)) >> 4));
    v = (v < 0 ? 0 : v);
    v = (v > 419430400 ? 419430400 : v);
    return (uint32_t)(v >> 12);
  }

  const bool bme_;
  uint16_t T1 = 0, P1 = 0;
  int16_t T2 = 0, T3 = 0, P2 = 0, P3 = 0, P4 = 0, P5 = 0, P6 = 0, P7 = 0, P8 = 0, P9 = 0;
  uint8_t H1 = 0, H3 = 0;
  int16_t H2 = 0, H4 = 0, H5 = 0;
  int8_t H6 = 0;
  uint8_t osrH_ = 0;
  int32_t tFine_ = 0;
  uint8_t ctrl_ = 0x25;
  float conv_ms_ = 5.5f;
};
