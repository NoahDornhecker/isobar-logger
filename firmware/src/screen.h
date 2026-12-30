// What the 1.3" display shows, without any hardware: pressure history and the 128 x 64 picture.
//
//   1013.25  hPa     mean of the last half second (station pressure, not reduced to sea level)
//            21.6°
//   /  +1.2 hPa  in 3 h      change over the last 3 h with a trend arrow
//   ~~~~~~~~~~~~~~~~~~       pressure over the last 6 h, one tick per hour, now at the right
//
// The layout follows the pictures of the case (hardware/isobar-case). No Arduino, no printf (this
// runs on the Pico's second core, and newlib's float formatting is not safe on both at once).
#pragma once
#include <math.h>
#include <stdint.h>
#include <string.h>

#include "screen_fonts.h"

#ifndef SCREEN_SPAN_S
#define SCREEN_SPAN_S (6 * 3600)  // time shown by the curve; the change is taken over half of it
#endif

// Pressure means of equal time slots, one per display column. A door pulse (some Pa for a second)
// disappears in a slot of 169 s.
class PressureTrend {
 public:
  static constexpr int COLS = 128;
  static constexpr uint32_t SLOT_MS = SCREEN_SPAN_S * 1000UL / COLS;
  static constexpr int REF = COLS / 2;       // slots between "then" and "now" of the change
  static constexpr int MIN_CHANGE = 2;       // slots needed to show a change
  static constexpr int MIN_ARROW = REF / 3;  // ... and to call it a trend (1 h)

  void clear() { *this = PressureTrend(); }

  // Move on to the time `ms` (millis(), may wrap). Slots without data stay empty.
  void tick(uint32_t ms) {
    if (!started_) {
      started_ = true;
      start_ = ms;
    }
    while (ms - start_ >= SLOT_MS) {
      head_ = (head_ + 1) % SLOTS;
      slot_[head_] = n_ ? (float)(sum_ / n_) : NAN;
      if (count_ < SLOTS) count_++;
      sum_ = 0;
      n_ = 0;
      start_ += SLOT_MS;
    }
    frac_ = (float)(ms - start_) / SLOT_MS;
  }

  void add(float pa, uint32_t ms) {
    tick(ms);
    sum_ += pa;
    n_++;
  }

  // Mean over one slot length that ended `k` slots ago (0 = now), NaN without data. Slides
  // continuously from slot to slot, so neither the curve's end nor the change jumps.
  float at(int k) const {
    float newer = k ? done(k - 1) : (n_ ? (float)(sum_ / n_) : NAN), older = done(k);
    if (isnan(older)) return newer;
    if (isnan(newer)) return older;
    return older + frac_ * (newer - older);
  }

  // Change (Pa) up to now and the slots it covers: REF, or less while the history is shorter.
  bool change(float &pa, int &slots) const {
    float now = at(0);
    if (isnan(now)) return false;
    for (int k = count_ - 1 < REF ? count_ - 1 : REF; k >= MIN_CHANGE; k--) {
      if (isnan(done(k))) continue;
      pa = now - at(k);
      slots = k;
      return true;
    }
    return false;
  }

 private:
  static constexpr int SLOTS = COLS + 1;
  float done(int k) const { return k < count_ ? slot_[(head_ + SLOTS - k) % SLOTS] : NAN; }

  float slot_[SLOTS] = {};
  int head_ = 0, count_ = 0;
  double sum_ = 0;
  uint32_t n_ = 0, start_ = 0;
  float frac_ = 0;
  bool started_ = false;
};

// 1 bit per pixel in the display's own order: 8 pages of 128 columns, lowest bit on top.
class Canvas {
 public:
  static constexpr int W = 128, H = 64;
  uint8_t page[H / 8][W];

  void clear() { memset(page, 0, sizeof(page)); }
  void dot(int x, int y) {
    if (x >= 0 && x < W && y >= 0 && y < H) page[y >> 3][x] |= 1 << (y & 7);
  }
  void line(int x0, int y0, int x1, int y1) {
    int dx = x1 > x0 ? x1 - x0 : x0 - x1, dy = y1 > y0 ? y0 - y1 : y1 - y0;
    int sx = x0 < x1 ? 1 : -1, sy = y0 < y1 ? 1 : -1, e = dx + dy;
    for (;;) {
      dot(x0, y0);
      if (x0 == x1 && y0 == y1) return;
      int e2 = 2 * e;
      if (e2 >= dy) e += dy, x0 += sx;
      if (e2 <= dx) e += dx, y0 += sy;
    }
  }
  static int width(const Font &f, const char *s) {
    int w = 0;
    for (; *s; s++)
      if (const Glyph *g = find(f, *s)) w += g->advance;
    return w;
  }
  // Text (Latin-1) with the pen starting at x on the baseline y.
  void text(int x, int y, const Font &f, const char *s) {
    for (; *s; s++) {
      const Glyph *g = find(f, *s);
      if (!g) continue;
      const uint8_t *b = f.bits + g->offset;
      for (int i = 0; i < g->w * g->h; i++)
        if (b[i >> 3] & (0x80 >> (i & 7))) dot(x + g->x + i % g->w, y + g->y + i / g->w);
      x += g->advance;
    }
  }
  void textRight(int right, int y, const Font &f, const char *s) { text(right - width(f, s), y, f, s); }

 private:
  static const Glyph *find(const Font &f, char c) {
    for (int i = 0; i < f.count; i++)
      if (f.glyphs[i].code == (uint8_t)c) return &f.glyphs[i];
    return nullptr;
  }
};

// `v` with 0..2 decimals; `plus` also shows a + sign. Returns the end of the string.
inline char *putNumber(char *out, float v, int decimals, bool plus = false) {
  int scale = decimals == 2 ? 100 : decimals == 1 ? 10 : 1;
  long n = lroundf(v * scale);
  if (n < 0) *out++ = '-';
  else if (n > 0 && plus) *out++ = '+';
  if (n < 0) n = -n;
  char rev[12];
  int k = 0;
  for (; n || k <= decimals; n /= 10) {
    if (k == decimals && decimals) rev[k++] = '.', decimals = -1;
    rev[k++] = '0' + n % 10;
  }
  while (k) *out++ = rev[--k];
  *out = 0;
  return out;
}

struct Reading {
  bool ok = false;     // the sensor delivers data
  float pa = 0, degC = 0;
};

// Trend arrow in a 9 x 8 box: -2 falls quickly, -1 falls, 0 steady, 1 rises, 2 rises quickly.
inline void drawArrow(Canvas &c, int x, int y, int dir) {
  auto ln = [&](int x0, int y0, int x1, int y1) {
    if (dir < 0) y0 = 7 - y0, y1 = 7 - y1;  // falling: upside down
    c.line(x + x0, y + y0, x + x1, y + y1);
  };
  if (!dir) {
    ln(0, 4, 8, 4), ln(5, 1, 8, 4), ln(5, 7, 8, 4);
  } else if (dir == 1 || dir == -1) {
    ln(0, 7, 7, 0), ln(3, 0, 7, 0), ln(7, 0, 7, 4);
  } else {
    ln(4, 0, 4, 7), ln(4, 0, 1, 3), ln(4, 0, 7, 3);
  }
}

// Change scaled to 3 h (Pa) -> arrow. 3.6 hPa in 3 h is where weather services say "quickly".
inline int trendArrow(float pa3h) {
  float a = fabsf(pa3h);
  int d = a < 50 ? 0 : a < 360 ? 1 : 2;
  return pa3h < 0 ? -d : d;
}

inline void drawScreen(Canvas &c, const Reading &r, const PressureTrend &trend) {
  constexpr int TEXT_Y = 29, TOP = 31, BOTTOM = 59, AXIS = 63;
  constexpr float MIN_SPAN = 100;  // Pa: the curve fills the height only from 1 hPa on
  char s[24];
  c.clear();

  // header, as in the pictures of the case
  if (r.ok) putNumber(s, r.pa / 100, 2);
  else strcpy(s, "----");
  c.text(0, 15, FONT_BIG, s);
  int left = Canvas::width(FONT_BIG, s);
  c.textRight(127, 8, FONT_UNIT, "h");  // the glyph is all of "hPa"
  if (r.ok) {
    for (int decimals = 1; decimals >= 0; decimals--) {  // drop the decimal if it gets too wide
      strcpy(putNumber(s, r.degC, decimals), "\xB0");
      if (127 - Canvas::width(FONT_TEXT, s) > left) break;
    }
    c.textRight(127, 19, FONT_TEXT, s);
  }

  // change and trend
  float d;
  int slots;
  if (!r.ok) {
    c.text(0, TEXT_Y, FONT_TEXT, "no sensor");
  } else if (!trend.change(d, slots)) {
    c.text(0, TEXT_Y, FONT_TEXT, "collecting data");
  } else {
    if (slots >= PressureTrend::MIN_ARROW) {
      drawArrow(c, 0, TEXT_Y - 7, trendArrow(d * PressureTrend::REF / slots));
    }
    strcpy(putNumber(s, d / 100, 1, true), " hPa");
    c.text(12, TEXT_Y, FONT_TEXT, s);
    float min = slots * (PressureTrend::SLOT_MS / 60000.0f);
    strcpy(s, "in ");
    if (min < 59.5f) strcpy(putNumber(s + 3, min, 0), " min");
    else if (slots == PressureTrend::REF) strcpy(putNumber(s + 3, min / 60, 0), " h");
    else strcpy(putNumber(s + 3, min / 60, 1), " h");
    c.textRight(127, TEXT_Y, FONT_TEXT, s);
  }

  // time axis with a tick per hour, counted back from now
  c.line(0, AXIS, 127, AXIS);
  for (long t = 3600; t < SCREEN_SPAN_S; t += 3600) {
    int x = 127 - (int)(t * PressureTrend::COLS / SCREEN_SPAN_S);
    c.line(x, AXIS - 2, x, AXIS - 1);
  }

  // curve
  float lo = NAN, hi = NAN;
  for (int k = 0; k < PressureTrend::COLS; k++) {
    lo = fminf(lo, trend.at(k));  // fminf / fmaxf skip NaN
    hi = fmaxf(hi, trend.at(k));
  }
  if (isnan(lo)) return;
  float span = fmaxf(hi - lo, MIN_SPAN), base = (lo + hi - span) / 2;
  int yPrev = -1;
  for (int k = PressureTrend::COLS - 1; k >= 0; k--) {
    float p = trend.at(k);
    int x = 127 - k, y = isnan(p) ? -1 : BOTTOM - (int)lroundf((p - base) / span * (BOTTOM - TOP));
    if (y >= 0) c.line(yPrev >= 0 ? x - 1 : x, yPrev >= 0 ? yPrev : y, x, y);
    yPrev = y;
  }
}
