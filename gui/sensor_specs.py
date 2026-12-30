"""
Datasheet numbers for the settings panel's predictions.

BMP280: BST-BMP280-DS001 (rev. 1.19)
    conversion time typ = 1 + 2*osr_t + 2*osr_p + 0.5 ms  (ch. 9.1; x1/x1 -> 5.5 ms)
    RMS pressure noise vs. osr_p and IIR coefficient (Table 'noise in pressure').
BME280: BST-BME280-DS002
    Same pressure/temperature core as the BMP280, plus humidity:
    conversion time typ = 1 + 2*osr_t + (2*osr_p + 0.5) + (2*osr_h + 0.5) ms (ch. 9.1;
    the humidity term drops out with osr_h = 0; x1/x1/x1 -> 8.0 ms).
    Pressure noise: the BMP280 table is used.
BMP581: BST-BMP581-DS004
    conversion time = t_p(osr_p) + t_t(osr_t) (spec table; x1/x1 -> 2.0 ms -> 498 Hz, Table 9)
    RMS pressure noise vs. osr_p at IIR bypass (Table 9).
    IIR -3 dB bandwidth normalised to the ODR (Table 10).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable, Optional

# BMP280: noise (Pa RMS); rows osr_p 1,2,4,8,16; columns IIR off,2,4,8,16
_N280 = {
    1: (3.3, 1.9, 1.2, 0.9, 0.4),
    2: (2.6, 1.5, 1.0, 0.6, 0.4),
    4: (2.1, 1.2, 0.8, 0.5, 0.3),
    8: (1.6, 1.0, 0.6, 0.4, 0.2),
    16: (1.3, 0.8, 0.5, 0.4, 0.2),
}
_IIR280 = (0, 2, 4, 8, 16)

# BMP581
_OSR581 = (1, 2, 4, 8, 16, 32, 64, 128)
_TP581 = dict(zip(_OSR581, (1.0, 1.7, 2.9, 5.4, 10.4, 20.4, 40.4, 80.4)))
_TT581 = dict(zip(_OSR581, (1.0, 1.1, 1.5, 2.1, 3.3, 5.8, 10.8, 20.8)))
_N581 = dict(zip(_OSR581, (0.78, 0.58, 0.41, 0.30, 0.21, 0.15, 0.11, 0.08)))
_IIR581 = (0, 1, 3, 7, 15, 31, 63, 127)
_BW581 = dict(zip(_IIR581[1:], (0.1147, 0.0459, 0.0212, 0.01025, 0.005041, 0.00250, 0.00125)))


def _iir_pole(sensor: str, c: int) -> float:
    """Pole a of y[n] = a*y[n-1] + (1-a)*x[n]."""
    if c <= 0:
        return 0.0
    return (c - 1) / c if sensor in ("bmp280", "bme280") else c / (c + 1)


def iir_noise_factor(sensor: str, c: int) -> float:
    a = _iir_pole(sensor, c)
    return math.sqrt((1 - a) / (1 + a))


def iir_f3db_norm(sensor: str, c: int) -> Optional[float]:
    """-3 dB frequency / sample rate, or None if the filter is off."""
    if c <= 0:
        return None
    if sensor == "bmp581":
        return _BW581[c]
    a = _iir_pole(sensor, c)
    cosw = 1 - (1 - a) ** 2 / (2 * a)
    return math.acos(max(-1.0, min(1.0, cosw))) / (2 * math.pi)


@dataclass(frozen=True)
class Spec:
    name: str
    osr: tuple[int, ...]
    iir: tuple[int, ...]
    addrs: tuple[str, ...]
    spi_hz: int
    conv_ms: Callable[[int, int, int], float]  # (osr_p, osr_t, osr_h) -> ms
    noise_pa: Callable[[int, int], float]  # (osr_p, iir) -> Pa RMS
    noise_from_table: Callable[[int], bool]  # iir -> datasheet value (True) or estimate
    osr_h: tuple[int, ...] = ()  # humidity oversampling options (0 = off); empty: no humidity


SPECS: dict[str, Spec] = {
    "bmp280": Spec(
        name="BMP280",
        osr=(1, 2, 4, 8, 16),
        iir=_IIR280,
        addrs=("0x77", "0x76"),
        spi_hz=10_000_000,
        conv_ms=lambda op, ot, oh=0: 1 + 2 * ot + 2 * op + 0.5,
        noise_pa=lambda op, c: _N280[op][_IIR280.index(c)],
        noise_from_table=lambda c: True,
    ),
    "bme280": Spec(
        name="BME280",
        osr=(1, 2, 4, 8, 16),
        iir=_IIR280,
        addrs=("0x77", "0x76"),
        spi_hz=10_000_000,
        conv_ms=lambda op, ot, oh=0: 1 + 2 * ot + 2 * op + 0.5 + (2 * oh + 0.5 if oh else 0),
        noise_pa=lambda op, c: _N280[op][_IIR280.index(c)],
        noise_from_table=lambda c: True,
        osr_h=(0, 1, 2, 4, 8, 16),
    ),
    "bmp581": Spec(
        name="BMP581",
        osr=_OSR581,
        iir=_IIR581,
        addrs=("0x47", "0x46"),
        spi_hz=12_000_000,
        conv_ms=lambda op, ot, oh=0: _TP581[op] + _TT581[ot],
        noise_pa=lambda op, c: _N581[op] * iir_noise_factor("bmp581", c),
        noise_from_table=lambda c: c == 0,
    ),
}


def snap_down(value: int, options: tuple[int, ...]) -> int:
    best = options[0]
    for o in options:
        if o <= value:
            best = o
    return best


@dataclass
class Prediction:
    conv_ms: float
    max_rate: float
    rate: float
    noise_pa: float
    noise_is_estimate: bool
    density: float  # Pa/sqrt(Hz), one-sided
    f3db: Optional[float]  # Hz


def predict(sensor: str, osr_p: int, osr_t: int, iir: int, rate: float, osr_h: int = 0) -> Prediction:
    sp = SPECS[sensor]
    conv = sp.conv_ms(osr_p, osr_t, osr_h if sp.osr_h else 0)
    fmax = 1e3 / conv
    f = fmax if rate <= 0 else min(rate, fmax)
    sigma = sp.noise_pa(osr_p, iir)
    # Density of the unfiltered white noise: sigma_0 / sqrt(f/2).
    sigma0 = sp.noise_pa(osr_p, 0)
    density = sigma0 / math.sqrt(f / 2)
    fn = iir_f3db_norm(sensor, iir)
    return Prediction(
        conv_ms=conv,
        max_rate=fmax,
        rate=f,
        noise_pa=sigma,
        noise_is_estimate=not sp.noise_from_table(iir),
        density=density,
        f3db=None if fn is None else fn * f,
    )
