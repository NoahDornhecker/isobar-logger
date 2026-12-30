#pragma once
#include <stdint.h>

// One raw sample as streamed to the host.
//   t_us  : micros() timestamp (wraps every ~71.6 min, host unwraps)
//   p_raw : pressure in sensor-specific LSB (see Sensor::pLsb())
//   T_raw : temperature in sensor-specific LSB (see Sensor::tLsb())
//   H_raw : relative humidity in sensor-specific LSB (see Sensor::hLsb()), BME280 only
struct Sample {
  uint32_t t_us = 0;
  int32_t p_raw = 0;
  int32_t T_raw = 0;
  int32_t H_raw = 0;
};
