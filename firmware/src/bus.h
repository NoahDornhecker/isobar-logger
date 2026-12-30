// Minimal register bus abstraction (I2C via Wire, SPI via SPI) for Bosch sensors.
// Address / chip select / clock can be changed at runtime.
#pragma once
#include <Arduino.h>
#include <SPI.h>
#include <Wire.h>

#include "platform.h"

class Bus {
 public:
  virtual ~Bus() = default;
  virtual void begin() = 0;
  virtual bool read(uint8_t reg, uint8_t *buf, size_t n) = 0;
  virtual bool write(uint8_t reg, uint8_t val) = 0;
  virtual bool isSPI() const = 0;
  virtual void describe(char *out, size_t len) const = 0;

  bool read8(uint8_t reg, uint8_t &val) { return read(reg, &val, 1); }
};

class I2CBus : public Bus {
 public:
  explicit I2CBus(TwoWire &wire) : w_(wire) {}

  void configure(uint8_t addr, uint32_t hz) {
    addr_ = addr;
    hz_ = hz;
  }
  void setAddr(uint8_t addr) { addr_ = addr; }
  uint8_t addr() const { return addr_; }

  void begin() override {
    w_.begin();
    w_.setClock(hz_);
    setI2CTimeout(hz_);
  }

  bool read(uint8_t reg, uint8_t *buf, size_t n) override {
    w_.beginTransmission(addr_);
    w_.write(reg);
    if (w_.endTransmission(false) != 0) return false;  // repeated start
    if (w_.requestFrom((int)addr_, (int)n) != (int)n) return false;
    for (size_t i = 0; i < n; i++) buf[i] = w_.read();
    return true;
  }

  bool write(uint8_t reg, uint8_t val) override {
    w_.beginTransmission(addr_);
    w_.write(reg);
    w_.write(val);
    return w_.endTransmission() == 0;
  }

  bool isSPI() const override { return false; }

  void describe(char *out, size_t len) const override {
    char pins[20];
    describeI2CPins(pins, sizeof(pins));  // only on boards with a choice of pins
    snprintf(out, len, "i2c clk=%lu addr=0x%02X%s", (unsigned long)hz_, addr_, pins);
  }

 private:
  TwoWire &w_;
  uint8_t addr_ = 0x77;
  uint32_t hz_ = 1000000;
};

class SPIBus : public Bus {
 public:
  explicit SPIBus(SPIClass &spi) : s_(spi), set_(10000000, MSBFIRST, SPI_MODE0) {}

  void configure(uint8_t cs, uint32_t hz) {
    cs_ = cs;
    hz_ = hz;
    set_ = SPISettings(hz, MSBFIRST, SPI_MODE0);
  }

  void begin() override {
    pinMode(cs_, OUTPUT);
    pinWriteFast(cs_, HIGH);
    s_.begin();
  }

  bool read(uint8_t reg, uint8_t *buf, size_t n) override {
    s_.beginTransaction(set_);
    pinWriteFast(cs_, LOW);
    s_.transfer(reg | 0x80);
    for (size_t i = 0; i < n; i++) buf[i] = s_.transfer(0x00);
    pinWriteFast(cs_, HIGH);
    s_.endTransaction();
    return true;
  }

  bool write(uint8_t reg, uint8_t val) override {
    s_.beginTransaction(set_);
    pinWriteFast(cs_, LOW);
    s_.transfer(reg & 0x7F);
    s_.transfer(val);
    pinWriteFast(cs_, HIGH);
    s_.endTransaction();
    return true;
  }

  bool isSPI() const override { return true; }

  void describe(char *out, size_t len) const override {
    snprintf(out, len, "spi clk=%lu cs=%u", (unsigned long)hz_, cs_);
  }

 private:
  SPIClass &s_;
  uint8_t cs_ = 10;
  uint32_t hz_ = 10000000;
  SPISettings set_;
};
