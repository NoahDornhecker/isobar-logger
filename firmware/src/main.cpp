// Barometer streamer for Teensy 4.1, Raspberry Pi Pico / Pico 2 and XIAO ESP32-C6: BMP280, BME280 and BMP581,
// runtime configurable. Up to two sensors stream at the same time (sensor 1 and sensor 2), each on
// I2C or SPI. Board-specific pins and helpers: platform.h. The XIAO ESP32-C6 also sends over WiFi: net.h.
//
// USB serial protocol (newline-terminated commands; the baud rate is irrelevant on USB)
//   host -> device
//     s                      start streaming (resets seq of both sensors)
//     x                      stop streaming
//     i                      print #INFO (and #INFO2)
//     scan                   look for sensors on I2C and on the SPI chip selects in use -> #FOUND ...
//     screen                 what the display shows (Pico) -> #SCREEN <address|none> <1024 bytes hex>
//     sync <number>          what the board's clock says -> #SYNC <number> <micros()>, to compare it with the host's
//     r <reg> [n]            read n (1..32) raw registers of sensor 1 -> #REG <reg> <hex bytes>
//     r2 <reg> [n]           the same for sensor 2 -> #REG2 ...
//     set k=v [k=v ...]      change the settings of sensor 1 and re-initialise it. Keys:
//         sensor = auto | bmp280 | bme280 | bmp581 | off
//         bus    = i2c | spi
//         addr   = 0x46 | 0x47 | 0x76 | 0x77 | auto      (I2C)
//         cs     = <pin>                                   (SPI; any free GPIO, see platform.h)
//         clk    = <Hz> | 0 (default: I2C 1 MHz, XIAO 400 kHz; SPI 10 MHz)
//         osr_p, osr_t = 1,2,4,8,16 (BMP280/BME280) | ... ,32,64,128 (BMP581)
//         osr_h  = 0,1,2,4,8,16 (BME280 humidity; 0 = off; ignored by the others)
//         iir    = 0,2,4,8,16 (BMP280/BME280) | 0,1,3,7,15,31,63,127 (BMP581)
//         rate   = <Hz> | 0 (0 = as fast as the oversampling allows)
//       Values are snapped down to the nearest valid one; #INFO shows what was applied.
//     set2 k=v [k=v ...]     the same for sensor 2 (off at power-up).
//       Both sensors on I2C share the bus and its clock (the last clk applied wins).
//       "auto" never picks the address / chip select the other sensor is using.
//       On a Pico, I2C is looked for on GP16/GP17 and on GP4/GP5 (one pair at a time, so both
//       I2C sensors must be on the same pair).
//       A sensor that is not found is retried every second, so it can be plugged in later
//       (sensor 2 on auto looks for a second sensor quietly). A sensor that stops answering
//       is reported (#ERR, then #INFO / #INFO2 with ok=0) and searched for again.
//   device -> host
//     #INFO sensor=.. chip_id=.. bus=.. clk=.. addr|cs=.. mode=.. osr_p=.. osr_t=.. osr_h=.. iir=..
//           rate=.. conv_ms=.. p_lsb=.. T_lsb=.. H_lsb=.. ok=0|1 board=teensy41|pico|pico2|xiao_c6 fw=1.1.0
//       fw: version of the firmware; 1.0.0 and older do not report it. Readers ignore keys they do not know.
//       (Pico: an I2C sensor also reports its pins, sda=.. scl=..)
//     #COLS seq,t_us,p_raw,T_raw[,H_raw]
//     #INFO2 ... / #COLS2 ...            the same for sensor 2 (sensor=off when disabled)
//     #FOUND <bus> [bmp581@0x47] [bmp280@0x76] [bme280@0x77] ...
//     #ERR <message>                     sensor 2 messages start with "sensor 2: "
//     #SYNC <number> <micros()>          answer to sync, sent at once; the same clock as t_us
//     <seq>,<t_us>,<p_raw>,<T_raw>[,<H_raw>]     sensor 1 data (integers); p = p_raw*p_lsb [Pa],
//                                                T = T_raw*T_lsb [degC], RH = H_raw*H_lsb [%]
//     2:<seq>,<t_us>,<p_raw>,<T_raw>[,<H_raw>]   sensor 2 data, same form
//     H_raw is only sent by a BME280 with osr_h > 0 (osr_h=0 and H_lsb=0 otherwise).
//     t_us of both sensors comes from the same micros() clock, so they can be compared directly.
//
// WiFi (XIAO ESP32-C6 only; the same protocol on TCP port 5810, see net.h). Names and passwords are
// hex-encoded UTF-8, "-" is empty.
//   host -> device
//     wifi                               print #WIFI
//     wifi scan                          look for networks -> #NET ... #NETS (USB only)
//     wifi join <name> <password>        join, and keep it in flash once it has worked (USB only)
//     wifi forget                        leave and delete the saved network (USB only)
//     resume                             TCP, as the first command: go on after a broken connection
//   device -> host
//     #WIFI state=off|joining|connected|failed id=.. port=.. saved=0|1 ssid=.. [ip=.. rssi=..]
//           [reason=notfound|password|other|none code=..]       (also when the state changes)
//     #NET rssi=.. sec=open|password|enterprise ssid=..         one per network found
//     #NETS n=.. error=0|1                                      end of the list
//     #HELLO isobar board=.. id=.. port=.. fw=..                TCP: first line; UDP: answer to ISOBAR?
//     #RESUME 0|1                        1: the samples go on (some lines may come twice)
//     #LINK rssi=.. waiting=..           TCP: every second; waiting = bytes in the buffer
//     #BYE <reason>                      TCP: the board closes the connection
//
// Default at power-up: sensor 1 = auto on I2C (BMP581 0x47/0x46, then BMP280 and BME280 at
// 0x77/0x76, told apart by chip ID), max rate; sensor 2 off.
#include <Arduino.h>
#include <stdlib.h>
#include <string.h>

#include "bmp280.h"
#include "bmp581.h"
#include "bus.h"
#include "net.h"
#include "display.h"
#include "platform.h"
#include "sensor.h"
#include "version.h"

// One sensor slot: its own bus objects (address / chip select), driver instances and state.
struct Channel {
  explicit Channel(uint8_t index)
      : id(index),
        i2c(Wire),
        spi(SPI),
        bmp280_i2c(i2c, false),
        bmp280_spi(spi, false),
        bme280_i2c(i2c, true),
        bme280_spi(spi, true),
        bmp581_i2c(i2c),
        bmp581_spi(spi) {}

  const uint8_t id;  // 1 or 2
  I2CBus i2c;
  SPIBus spi;
  BMx280Sensor bmp280_i2c, bmp280_spi, bme280_i2c, bme280_spi;
  BMP581Sensor bmp581_i2c, bmp581_spi;

  Config cfg;      // requested
  Config applied;  // what is running
  Sensor *sensor = nullptr;
  uint32_t seq = 0;
  uint32_t lastInitTry = 0;
  uint32_t lastGood = 0;  // millis() of the last sample (or of the init)
  uint32_t lastService = 0;  // millis() of the last service() call

  bool enabled() const { return cfg.sensor != Config::OFF; }
  bool ok() const { return sensor && sensor->ok(); }
  Bus &bus() { return applied.spi ? (Bus &)spi : (Bus &)i2c; }

  Sensor *pick(uint8_t type, bool useSpi) {
    if (type == Config::BMP581) return useSpi ? (Sensor *)&bmp581_spi : (Sensor *)&bmp581_i2c;
    if (type == Config::BME280) return useSpi ? (Sensor *)&bme280_spi : (Sensor *)&bme280_i2c;
    return useSpi ? (Sensor *)&bmp280_spi : (Sensor *)&bmp280_i2c;
  }
};

static Channel ch1(1), ch2(2);
static char err[112];

static Channel &other(const Channel &c) { return c.id == 1 ? ch2 : ch1; }

// True if `c` would talk to the device that the other channel is running.
static bool takenByOther(const Channel &c, bool useSpi, uint8_t addr, uint8_t cs) {
  const Channel &o = other(c);
  if (!o.ok() || o.applied.spi != useSpi) return false;
  return useSpi ? o.applied.cs == cs : o.applied.addr == addr;
}

static void setupBus(Channel &c) {
  if (c.cfg.spi) {
    c.spi.configure(c.cfg.cs, c.cfg.clk ? c.cfg.clk : 10000000);
    c.spi.begin();
  } else {
    uint32_t hz = c.cfg.clk ? c.cfg.clk : I2C_DEFAULT_HZ;
    if (I2C_MAX_HZ) hz = min(hz, I2C_MAX_HZ);
    c.i2c.configure(c.cfg.addr ? c.cfg.addr : 0x77, hz);
    c.i2c.begin();
  }
}

// I2C may move to another pin pair only while no other sensor is running on it.
static uint8_t usableI2CPairs(const Channel &c) {
  const Channel &o = other(c);
  return o.ok() && !o.applied.spi ? 1 : I2C_PAIRS;
}

static const char *typeName(uint8_t type) {
  switch (type) {
    case Config::BMP280: return "BMP280";
    case Config::BME280: return "BME280";
    case Config::BMP581: return "BMP581";
    default: return "BMP280/BME280/BMP581";
  }
}

static void reportError(const Channel &c, const char *msg) {
  out.printf(c.id == 1 ? "#ERR %s\n" : "#ERR sensor 2: %s\n", msg);
}

static void printInfo(Channel &c) {
  const char *tag = c.id == 1 ? "" : "2";
  char b[64] = "none";
  bool ok = c.ok();
  if (ok) {
    if (c.applied.spi) c.spi.describe(b, sizeof(b));
    else c.i2c.describe(b, sizeof(b));
  }
  const char *name = ok ? c.sensor->name() : (c.enabled() ? "none" : "off");
  out.printf(
      "#INFO%s sensor=%s chip_id=0x%02X bus=%s mode=%s osr_p=%u osr_t=%u osr_h=%u iir=%u rate=%g "
      "conv_ms=%.2f p_lsb=%.10g T_lsb=%.10g H_lsb=%.10g ok=%d board=%s fw=" FIRMWARE_VERSION "\n",
      tag, name, ok ? c.sensor->chipId() : 0, b, ok ? c.sensor->modeName() : "-", c.applied.osr_p,
      c.applied.osr_t, c.applied.osr_h, c.applied.iir, (double)c.applied.rate,
      ok ? (double)c.sensor->convTimeMs() : 0.0, ok ? c.sensor->pLsb() : 1.0,
      ok ? c.sensor->tLsb() : 1.0, ok ? c.sensor->hLsb() : 0.0, ok ? 1 : 0, LOGGER_BOARD);
  out.printf("#COLS%s %s\n", tag,
                ok && c.sensor->hasHumidity() ? "seq,t_us,p_raw,T_raw,H_raw" : "seq,t_us,p_raw,T_raw");
}

static void printInfo(Channel &c);

// Sensor 1 has priority over a sensor 2 that is only on auto: if sensor 2 holds the device that
// sensor 1 wants (it may have picked it up while sensor 1 had lost it), sensor 2 lets go.
static bool releaseAutoSensor2(const Channel &c, bool useSpi, uint8_t addr, uint8_t cs) {
  if (c.id != 1 || ch2.cfg.sensor != Config::AUTO || !takenByOther(c, useSpi, addr, cs)) return false;
  ch2.sensor = nullptr;
  ch2.lastInitTry = millis();
  return true;
}

static void printInfoAll() {
  printInfo(ch1);
  printInfo(ch2);
}

// Try the requested sensor type(s) and address(es). Returns true on success.
// quiet: background retry, do not report "not found" again.
static bool applyConfig(Channel &c, bool quiet = false) {
  c.lastInitTry = millis();
  c.sensor = nullptr;
  if (!c.enabled()) return false;
  // Sensor 2 on auto looks for a *second* sensor. While sensor 1 has none (e.g. it just lost its
  // sensor to a bus glitch), sensor 2 must not grab that one: wait until sensor 1 runs again.
  if (c.id == 2 && c.cfg.sensor == Config::AUTO && ch1.enabled() && !ch1.ok()) return false;
  setupBus(c);

  const uint8_t types_auto[] = {Config::BMP581, Config::BMP280, Config::BME280};
  const uint8_t *types = types_auto;
  uint8_t ntypes = 3;
  if (c.cfg.sensor != Config::AUTO) {
    types = &c.cfg.sensor;
    ntypes = 1;
  }
  err[0] = 0;
  bool blocked = false;
  // I2C: all types on the current pin pair, then on the other one (boards with a choice of pins).
  const uint8_t pairs = c.cfg.spi ? 1 : usableI2CPairs(c);
  for (uint8_t i = 0; i < pairs * ntypes; i++) {
    const uint8_t k = i % ntypes;
    if (i && !k) {
      nextI2CPair();
      setupBus(c);
    }
    uint8_t type = types[k];
    uint8_t addrs[2] = {0, 0};
    uint8_t naddr = 1;
    if (!c.cfg.spi) {
      if (c.cfg.addr) {
        addrs[0] = c.cfg.addr;
      } else if (type == Config::BMP581) {
        addrs[0] = 0x47, addrs[1] = 0x46, naddr = 2;
      } else {
        addrs[0] = 0x77, addrs[1] = 0x76, naddr = 2;
      }
    }
    for (uint8_t a = 0; a < naddr; a++) {
      // Never probe or reset the device the other sensor is running (unless sensor 2 only got it by auto).
      if (releaseAutoSensor2(c, c.cfg.spi, addrs[a], c.cfg.cs)) printInfo(ch2);
      if (takenByOther(c, c.cfg.spi, addrs[a], c.cfg.cs)) {
        blocked = true;
        continue;
      }
      if (!c.cfg.spi) c.i2c.setAddr(addrs[a]);
      Sensor *s = c.pick(type, c.cfg.spi);
      i2cWasStuck();  // forget earlier timeouts
      if (!s->probe() && !(i2cWasStuck() && s->probe())) continue;
      Config applied = c.cfg;
      if (s->begin(applied, err, sizeof(err))) {
        applied.sensor = type;
        if (!c.cfg.spi) applied.addr = addrs[a];
        if (!s->hasHumidity()) applied.osr_h = 0;
        c.applied = applied;
        c.sensor = s;
        c.lastGood = millis();
        if (streaming) s->restart();
        return true;
      }
    }
  }
  if (!err[0]) {
    if (blocked && (c.cfg.addr || c.cfg.spi)) {
      snprintf(err, sizeof(err), "that %s is already used by sensor %u",
               c.cfg.spi ? "chip select" : "address", other(c).id);
    } else {
      snprintf(err, sizeof(err), "no %s found on %s%s", typeName(c.cfg.sensor), c.cfg.spi ? "SPI" : "I2C",
               blocked ? (other(c).id == 1 ? " (besides the one sensor 1 uses)" : " (besides the one sensor 2 uses)") : "");
    }
  }
  // Sensor 2 on auto just looks for a second sensor; not finding one is normal.
  if (!quiet && !(c.id == 2 && c.cfg.sensor == Config::AUTO)) reportError(c, err);
  return false;
}

// No sample for this long means the sensor is gone (unplugged, bus fault).
static uint32_t lostAfterMs(const Channel &c) {
  float ms = 20.0f * c.sensor->convTimeMs();
  if (c.applied.rate > 0) ms = max(ms, 3000.0f / c.applied.rate);
  return (uint32_t)max(ms, 500.0f);
}

static void scanSpi(Channel &c, uint8_t cs) {
  c.spi.configure(cs, c.cfg.clk ? c.cfg.clk : 10000000);
  c.spi.begin();
  out.print("#FOUND spi");
  if (c.bmp581_spi.probe()) out.printf(" bmp581@cs%u", cs);
  if (c.bmp280_spi.probe()) out.printf(" bmp280@cs%u", cs);
  if (c.bme280_spi.probe()) out.printf(" bme280@cs%u", cs);
  out.println();
  if (c.ok() && c.applied.spi) c.spi.configure(c.applied.cs, c.applied.clk ? c.applied.clk : 10000000);
}

// Print the sensors on the current I2C pins; returns how many there are.
static uint8_t scanI2C() {
  uint8_t found = 0;
  uint8_t keep = ch1.i2c.addr();
  const uint8_t a581[] = {0x46, 0x47}, a280[] = {0x76, 0x77};
  for (uint8_t a : a581) {
    ch1.i2c.setAddr(a);
    if (ch1.bmp581_i2c.probe()) found++, out.printf(" bmp581@0x%02X", a);
  }
  for (uint8_t a : a280) {
    ch1.i2c.setAddr(a);
    if (ch1.bmp280_i2c.probe()) found++, out.printf(" bmp280@0x%02X", a);
    else if (ch1.bme280_i2c.probe()) found++, out.printf(" bme280@0x%02X", a);
  }
  ch1.i2c.setAddr(keep);
  return found;
}

static void scan() {
  // I2C: probing only reads the chip ID, so it does not disturb a running sensor.
  if (ch1.cfg.spi && !ch1.ok()) ch1.i2c.begin();
  out.print("#FOUND i2c");
  bool busy = (ch1.ok() && !ch1.applied.spi) || (ch2.ok() && !ch2.applied.spi);
  for (uint8_t i = 0; !scanI2C() && !busy && i + 1 < I2C_PAIRS; i++) {
    nextI2CPair();
    ch1.i2c.begin();
  }
  out.println();
  if (ch1.cfg.spi) scanSpi(ch1, ch1.cfg.cs);
  if (ch2.enabled() && ch2.cfg.spi && !(ch1.cfg.spi && ch1.cfg.cs == ch2.cfg.cs)) scanSpi(ch2, ch2.cfg.cs);
}

static bool parseKV(char *tok, Config &c) {
  char *eq = strchr(tok, '=');
  if (!eq) return false;
  *eq = 0;
  const char *k = tok, *v = eq + 1;
  if (!strcmp(k, "sensor")) {
    if (!strcmp(v, "auto")) c.sensor = Config::AUTO;
    else if (!strcmp(v, "bmp280")) c.sensor = Config::BMP280;
    else if (!strcmp(v, "bme280")) c.sensor = Config::BME280;
    else if (!strcmp(v, "bmp581")) c.sensor = Config::BMP581;
    else if (!strcmp(v, "off")) c.sensor = Config::OFF;
    else return false;
  } else if (!strcmp(k, "bus")) {
    if (!strcmp(v, "i2c")) c.spi = false;
    else if (!strcmp(v, "spi")) c.spi = true;
    else return false;
  } else if (!strcmp(k, "addr")) {
    c.addr = strcmp(v, "auto") ? (uint8_t)strtol(v, nullptr, 0) : 0;
  } else if (!strcmp(k, "cs")) {
    c.cs = (uint8_t)atoi(v);
  } else if (!strcmp(k, "clk")) {
    c.clk = (uint32_t)strtoul(v, nullptr, 0);
  } else if (!strcmp(k, "osr_p")) {
    c.osr_p = (uint8_t)constrain(atoi(v), 1, 128);
  } else if (!strcmp(k, "osr_t")) {
    c.osr_t = (uint8_t)constrain(atoi(v), 1, 128);
  } else if (!strcmp(k, "osr_h")) {
    c.osr_h = (uint8_t)constrain(atoi(v), 0, 16);
  } else if (!strcmp(k, "iir")) {
    c.iir = (uint8_t)constrain(atoi(v), 0, 127);
  } else if (!strcmp(k, "rate")) {
    float r = atof(v);
    c.rate = r > 0 ? r : 0;
  } else {
    return false;
  }
  return true;
}

static void handleSet(Channel &c, char *args) {
  Config n = c.cfg;
  char *save = nullptr;
  for (char *tok = strtok_r(args, " ", &save); tok; tok = strtok_r(nullptr, " ", &save)) {
    if (!parseKV(tok, n)) {
      char msg[64];
      snprintf(msg, sizeof(msg), "bad setting '%s'", tok);
      reportError(c, msg);
      return;
    }
  }
  if (n.spi && !csPinValid(n.cs)) {
    char msg[96];
    snprintf(msg, sizeof(msg), "pin %u cannot be a chip select on this board (%s)", n.cs, LOGGER_BOARD);
    reportError(c, msg);
    return;
  }
  c.cfg = n;
  applyConfig(c);
  printInfo(c);
}

static void handleRegRead(Channel &c, char *args) {
  char *end = nullptr;
  uint8_t reg = (uint8_t)strtoul(args, &end, 0);
  int n = constrain(end && *end ? atoi(end) : 1, 1, 32);
  uint8_t b[32];
  if (!c.ok() || !c.bus().read(reg, b, n)) {
    reportError(c, "register read failed");
    return;
  }
  out.printf(c.id == 1 ? "#REG 0x%02X" : "#REG2 0x%02X", reg);
  for (int i = 0; i < n; i++) out.printf(" %02X", b[i]);
  out.println();
}

static void handleLine(char *line) {
  while (*line == ' ') line++;
  if (!*line) return;
  if (!strncmp(line, "sync ", 5)) {
    out.printf("#SYNC %.20s %lu\n", line + 5, (unsigned long)micros());
  } else if (!strcmp(line, "s")) {
    net::startStream();
    for (Channel *c : {&ch1, &ch2}) {
      c->seq = 0;
      if (c->sensor) c->sensor->restart();
    }
    streaming = true;
    printInfoAll();
  } else if (!strcmp(line, "x")) {
    if (net::mayStop()) streaming = false;
  } else if (!strcmp(line, "i")) {
    printInfoAll();
  } else if (!strcmp(line, "scan")) {
    scan();
  } else if (!strcmp(line, "screen")) {
    display::dump();
  } else if (line[0] == 'r' && line[1] == ' ') {  // raw register dump (diagnostics)
    handleRegRead(ch1, line + 2);
  } else if (line[0] == 'r' && line[1] == '2' && line[2] == ' ') {
    handleRegRead(ch2, line + 3);
  } else if (!strncmp(line, "set2", 4) && (line[4] == ' ' || line[4] == 0)) {
    handleSet(ch2, line + 4);
  } else if (!strncmp(line, "set", 3) && (line[3] == ' ' || line[3] == 0)) {
    handleSet(ch1, line + 3);
#if defined(LOGGER_WIFI)
  } else if (!strncmp(line, "wifi", 4) && (line[4] == ' ' || line[4] == 0)) {
    net::command(line + 4);
#endif
  } else {
    out.printf("#ERR unknown command '%s'\n", line);
  }
}

static void handleSerial() {
  static char buf[320];
  static size_t n = 0;
  while (Serial.available()) {
    char ch = (char)Serial.read();
    if (ch == '\n' || ch == '\r') {
      buf[n] = 0;
      net::usbLine(buf);
      n = 0;
    } else if (n < sizeof(buf) - 1) {
      buf[n++] = ch;
    }
  }
}

// Returns true when a sample was read.
static bool service(Channel &c) {
  if (!c.enabled()) return false;
  // If the whole loop was held up (e.g. USB writes blocked because the host stopped reading), the
  // silence is not the sensor's fault: don't count that time towards "stopped answering".
  uint32_t now = millis();
  if (now - c.lastService > 50) {
    // Keep only the silence before the hold-up. lastGood must not end up after `now`: the
    // unsigned difference below would wrap and report a running sensor as gone.
    int32_t silent = (int32_t)(c.lastService - c.lastGood);
    c.lastGood = now - (silent > 0 ? (uint32_t)silent : 0);
  }
  c.lastService = now;
  if (!c.ok()) {
    // Retrying only costs a chip-ID read per candidate while nothing answers,
    // so it does not disturb the other sensor's sampling.
    if (millis() - c.lastInitTry > 1000) {
      if (applyConfig(c, true)) printInfo(c);
    }
    return false;
  }
  if (millis() - c.lastGood > lostAfterMs(c)) {
    reportError(c, "stopped answering");
    c.sensor = nullptr;
    c.lastInitTry = millis();
    printInfo(c);
    return false;
  }
  Sample s;
  if (!c.sensor->poll(s)) return false;
  c.lastGood = millis();
  if (c.id == 1) display::add(s);
  if (streaming) {
    char line[72];
    const char *pre = c.id == 1 ? "" : "2:";
    int n = c.sensor->hasHumidity()
                ? snprintf(line, sizeof(line), "%s%lu,%lu,%ld,%ld,%ld\n", pre, (unsigned long)c.seq++,
                           (unsigned long)s.t_us, (long)s.p_raw, (long)s.T_raw, (long)s.H_raw)
                : snprintf(line, sizeof(line), "%s%lu,%lu,%ld,%ld\n", pre, (unsigned long)c.seq++,
                           (unsigned long)s.t_us, (long)s.p_raw, (long)s.T_raw);
    net::sendLine(line, n);
    if (c.id == 1 && (c.seq & 0x7F) == 0) ledToggle();
  }
  return true;
}

// How long nothing is due, in microseconds (0: a sensor has to be asked now).
static uint32_t quietUs() {
  uint32_t us = 1000000;
  for (Channel *c : {&ch1, &ch2})
    if (c->ok()) us = min(us, c->sensor->quietUs());
  return us;
}

void setup() {
  setupSerial();
  pinMode(LED_BUILTIN, OUTPUT);
  ledOff();
  setupPins();
  ch2.cfg.sensor = Config::OFF;
  uint32_t t0 = millis();
  while (!Serial && millis() - t0 < 2000) {
  }
  applyConfig(ch1);
  printInfoAll();
  net::begin(handleLine);
}

static void step() {
  handleSerial();
  bool sampled = service(ch1);
  sampled |= service(ch2);
  net::poll(sampled);
  if (!net::usesRadio()) setClock(ch2.ok());
  rest(quietUs());
  const Config &a = ch1.applied;
  display::handOver(ch1.ok() ? ch1.sensor : nullptr, a.sensor << 16 | a.spi << 8 | (a.spi ? a.cs : a.addr));
}

void loop() {
  do step();
  while (STAY_IN_LOOP);
}
