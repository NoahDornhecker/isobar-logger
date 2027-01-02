// Where replies and samples go: USB serial, and on boards with WiFi also one viewer on the network.
//
// Boards without WiFi: everything here is a thin wrapper around Serial.
//
// WiFi (XIAO ESP32-C6):
//   - The network is set over USB only ("wifi join") and kept in the board's flash once it worked.
//   - The board listens on TCP port 5810 and speaks the same protocol there as on USB. It greets a
//     viewer with #HELLO and then waits for its first command. One viewer at a time: a new one
//     takes over with its first command, the old one gets #BYE.
//   - Samples pass through a buffer in RAM (~7 s at 500 Sa/s), so the sampling never waits for the
//     network. If the connection breaks, the buffer keeps filling; "resume" on the next connection
//     continues where the data stopped. The last KEEP bytes are sent again, because what the network
//     stack had accepted may not have arrived (the viewer drops the repeated lines by their number).
//   - While a viewer receives the samples over USB, the radio is off: the board stays cooler. It comes
//     back for "wifi scan" and "wifi join", and when the viewer on USB is gone.
//   - "wifi sleep on" lets the radio sleep between the packets to a viewer on the network, also to
//     stay cooler. The samples then go out in bursts.
//   - "ISOBAR?" as a UDP broadcast on the same port is answered with the #HELLO line, so the viewer
//     finds the board without knowing its address.
#pragma once
#include "platform.h"
#include "version.h"

static bool streaming = false;

#if !defined(LOGGER_WIFI)

static auto &out = Serial;

namespace net {
static void (*handle)(char *line) = nullptr;
inline void begin(void (*handler)(char *)) { handle = handler; }
inline void usbLine(char *line) { handle(line); }
inline void poll(bool = false) {}
inline void sendLine(const char *line, size_t n) { Serial.write(line, n); }
inline bool startStream() { return true; }
inline bool mayStop() { return true; }
inline bool usesRadio() { return false; }
}  // namespace net

#else

#include <Preferences.h>
#include <WiFi.h>
#include <esp_mac.h>
#include <fcntl.h>
#include <lwip/sockets.h>

namespace net {

constexpr uint16_t PORT = 5810;  // TCP for the viewer, UDP for the search
constexpr uint32_t BACKLOG = 131072, KEEP = 8192;  // bytes; BACKLOG is a power of two
constexpr uint32_t RESERVE = 2048;     // kept free of samples, for replies and messages
constexpr uint32_t PACKET = 1400;      // send at once when this much is waiting ...
constexpr uint32_t SEND_MS = 20;       // ... or after this time
constexpr uint32_t BURST_MS = 250;     // with radio sleep: everything at once, this often
constexpr uint32_t JOIN_MS = 15000;    // give up on a network after this time
constexpr uint32_t REJOIN_MS = 5000;   // lost: try the same access point for this long, then search
constexpr uint32_t USB_IDLE_MS = 2000; // the radio comes back when USB has not been used for this long

enum Link : uint8_t { USB = 1, NET = 2, BOTH = 3 };
static Link source = USB;  // where the command being handled came from
static bool inCommand = false;
static void (*handle)(char *line) = nullptr;
static Link owner = USB;   // where the samples go

// ---- buffer between sampling and network ----
class Backlog {
 public:
  bool begin() {
    for (size_ = BACKLOG; size_ > 2 * KEEP; size_ /= 2)
      if ((buf_ = (uint8_t *)malloc(size_))) return true;
    size_ = 0;
    return false;
  }
  void clear() { head_ = tail_ = kept_ = 0; }
  uint32_t waiting() const { return head_ - tail_; }
  // All or nothing, so there are no torn lines.
  bool put(const uint8_t *d, uint32_t n, uint32_t reserve) {
    if (!buf_ || waiting() + n + reserve + KEEP > size_) return false;
    for (uint32_t i = 0; i < n; i++) buf_[(head_ + i) & (size_ - 1)] = d[i];
    head_ += n;
    return true;
  }
  const uint8_t *next(uint32_t &n) const {  // the part up to the end of the memory
    const uint32_t at = tail_ & (size_ - 1);
    n = min(waiting(), size_ - at);
    return buf_ + at;
  }
  void sent(uint32_t n) {
    tail_ += n;
    kept_ = min(kept_ + n, KEEP);
  }
  // Go back over what was sent last, to the start of a line.
  void rewind() {
    const bool all = kept_ < KEEP;  // back to the very beginning: that is a line start
    tail_ -= kept_;
    kept_ = 0;
    if (all) return;
    while (waiting() && buf_[tail_++ & (size_ - 1)] != '\n') {
    }
  }

 private:
  uint8_t *buf_ = nullptr;
  uint32_t size_ = 0, head_ = 0, tail_ = 0, kept_ = 0;  // head_, tail_ count bytes and may wrap
};
static Backlog backlog;

// ---- output ----
static int client = -1;
static int candidate = -1;  // connected, but has not sent a command yet
static uint32_t candidateSince = 0;
static bool greeted = false;  // the client has sent its first command
static bool radioSleep = false;  // the radio may also sleep while a viewer is connected (cooler)
static bool burst = false;       // radio sleep: sending until nothing is waiting

static Link target() { return inCommand ? source : streaming ? owner : BOTH; }

class Out : public Print {
 public:
  size_t write(uint8_t c) override { return write(&c, 1); }
  size_t write(const uint8_t *b, size_t n) override {
    const Link to = target();
    if (to & USB) Serial.write(b, n);
    if ((to & NET) && (client >= 0 || (streaming && owner == NET))) backlog.put(b, n, 0);
    return n;
  }
};
static Out out;

// Run one command; the replies go to where it came from.
static void run(Link from, char *line) {
  source = from;
  inCommand = true;
  handle(line);
  inCommand = false;
  source = USB;
}

static void usbLine(char *line) { run(USB, line); }

// One sample. A line that does not fit is dropped as a whole; its number shows that it is missing.
static void sendLine(const char *line, size_t n) {
  if (owner == NET) backlog.put((const uint8_t *)line, n, RESERVE);
  else if (Serial.availableForWrite() >= (int)n) Serial.write((const uint8_t *)line, n);
}

// Without a viewer the radio always sleeps between the beacons of the access point.
static void setRadio() { WiFi.setSleep(client < 0 || radioSleep); }

static void sendNow(const char *text) { send(client, text, strlen(text), MSG_DONTWAIT); }

static void dropClient(const char *why = nullptr) {
  if (client < 0) return;
  if (why) {
    sendNow(",,,,,\n#BYE ");  // the last line may be incomplete: make it unreadable, not wrong
    sendNow(why);
    sendNow("\n");
  }
  close(client);
  client = -1;
  greeted = false;
  setRadio();
}

static void dropCandidate() {
  if (candidate >= 0) close(candidate);
  candidate = -1;
}

static int server = -1, finder = -1;

static void closeSockets() {
  dropCandidate();
  if (server >= 0) close(server);
  if (finder >= 0) close(finder);
  server = finder = -1;
}

// "s": the samples go to whoever asked last.
static void pause();
static bool startStream() {
  if (streaming && owner != source) {
    if (owner == NET) {
      dropClient("the viewer on USB has taken over");
      backlog.clear();
      delay(100);  // for the goodbye, before the radio goes off
    } else {
      Serial.println("#ERR the samples now go to the viewer on WiFi");
    }
  }
  owner = source;
  if (owner == USB) pause();  // now, because it takes a moment: no gap in the samples
  return true;
}

// "x" only stops the samples of the one who sends it.
static bool mayStop() { return owner == source; }

// ---- identity ----
static char id[13] = "";  // MAC address, also the USB serial number (there with colons)

static void hello(char *buf, size_t len) {
  snprintf(buf, len, "#HELLO isobar board=%s id=%s port=%u fw=" FIRMWARE_VERSION "\n", LOGGER_BOARD, id, PORT);
}

// ---- WiFi network ----
enum State : uint8_t { OFF, JOINING, CONNECTED, FAILED, PAUSED };  // OFF: no network set; PAUSED: USB is in use
static State state = OFF;
static bool radioOn = false;
static String lastIp;  // on this network, for the viewer on USB
static String ssid, pass;    // in use
static bool trial = false;   // not saved yet: only once it has worked
static uint32_t joinStart = 0;
static bool searching = false;  // looking for the strongest access point of the network
static bool rejoin = false;     // connection lost, the core tries the same access point again
static uint8_t attempts = 0;
static bool scanning = false;
static volatile uint8_t reason = 0;  // why the last attempt failed (set by the WiFi task)
static volatile bool up = false;     // connected, with an address (set by the WiFi task)

static void printHex(const String &s) {
  if (!s.length()) out.print('-');
  for (size_t i = 0; i < s.length(); i++) out.printf("%02X", (uint8_t)s[i]);
}

static const char *reasonText() {
  switch (reason) {
    case WIFI_REASON_NO_AP_FOUND: return "notfound";
    case WIFI_REASON_AUTH_EXPIRE:
    case WIFI_REASON_AUTH_FAIL:
    case WIFI_REASON_4WAY_HANDSHAKE_TIMEOUT:
    case WIFI_REASON_HANDSHAKE_TIMEOUT:
    case WIFI_REASON_MIC_FAILURE: return "password";
    case 0: return "none";
    default: return "other";
  }
}

// Never prints the password.
static void printWifi() {
  static const char *NAMES[] = {"off", "joining", "connected", "failed", "paused"};
  out.printf("#WIFI state=%s id=%s port=%u saved=%d ssid=", NAMES[state], id, PORT, state != OFF && !trial);
  printHex(ssid);
  if (state == CONNECTED) out.printf(" ip=%s rssi=%d", WiFi.localIP().toString().c_str(), WiFi.RSSI());
  if (state == PAUSED && lastIp.length()) out.printf(" ip=%s", lastIp.c_str());
  if (state == FAILED) out.printf(" reason=%s code=%u", reasonText(), reason);
  out.printf(" sleep=%d", radioSleep);
  out.println();
}

static void setState(State s) {
  if (s == state) return;
  state = s;
  printWifi();
}

static void radio(bool on) {
  if (on == radioOn) return;
  radioOn = on;
  if (on) {
    setClock(true);
    WiFi.mode(WIFI_STA);
    WiFi.setAutoReconnect(true);
    WiFi.setScanMethod(WIFI_ALL_CHANNEL_SCAN);  // the strongest access point of the network, not the first one
    setRadio();
  } else {
    dropClient();
    closeSockets();
    WiFi.mode(WIFI_OFF);
    up = false;
  }
}

static bool usesRadio() { return radioOn; }

// Whether a viewer on USB receives the samples. It counts as gone when it stops them or closes the port.
static bool usbInUse() {
  static uint32_t seen = 0;
  static bool ever = false;
  if (streaming && owner == USB && Serial) {
    seen = millis();
    ever = true;
  }
  return ever && millis() - seen < USB_IDLE_MS;
}

// Radio off while USB is in use: the case stays cooler. A search for "Find" is finished first, and so is
// the attempt to join a network that has not been reached yet. An attempt to get back to a network that
// was reached before is given up at once, because switching the radio off later costs a gap in the samples.
static void pause() {
  if (!radioOn || scanning || ((searching || state == JOINING) && (trial || !lastIp.length()))) return;
  searching = false;
  radio(false);
  WiFi.scanDelete();
  if (state != OFF) setState(PAUSED);
}

// A network may have several access points, and the driver's own quick search often misses the
// strongest one. So search first, then connect() to the one that was found.
static void join() {
  WiFi.disconnect(false, false, 300);  // wait for it, or the old connection counts as the new one
  up = false;
  reason = 0;
  rejoin = false;
  joinStart = millis();
  WiFi.scanDelete();
  WiFi.scanNetworks(true);
  searching = true;
}

static void connect() {
  const int n = WiFi.scanComplete();
  if (n == WIFI_SCAN_RUNNING) return;
  searching = false;
  int best = -1;
  for (int i = 0; i < n; i++)
    if (WiFi.SSID(i) == ssid && (best < 0 || WiFi.RSSI(i) > WiFi.RSSI(best))) best = i;
  const char *p = pass.length() ? pass.c_str() : nullptr;
  joinStart = millis();
  // Not found: it may be hidden. Every other attempt leaves the choice to the driver, in case the
  // strongest access point turns the board away.
  if (best < 0 || attempts++ % 2) {
    WiFi.begin(ssid.c_str(), p);
  } else {
    uint8_t ap[6];
    memcpy(ap, WiFi.BSSID(best), 6);
    WiFi.begin(ssid.c_str(), p, WiFi.channel(best), ap);
  }
  WiFi.scanDelete();
}

static void loadNetwork() {
  Preferences p;
  ssid = pass = "";
  if (p.begin("wifi", true)) {
    ssid = p.getString("ssid", "");
    pass = p.getString("pass", "");
    radioSleep = p.getBool("sleep", false);
    p.end();
  }
  trial = false;
}

static void saveNetwork(bool forget = false) {
  Preferences p;
  if (!p.begin("wifi", false)) return;
  if (forget) {
    p.remove("ssid");
    p.remove("pass");
  } else {
    p.putString("ssid", ssid);
    p.putString("pass", pass);
  }
  p.end();
}

static void saveSleep(bool on) {
  if (on == radioSleep) return;
  radioSleep = on;
  setRadio();
  Preferences p;
  if (!p.begin("wifi", false)) return;
  p.putBool("sleep", on);
  p.end();
}

static bool unhex(const char *s, String &to, size_t most) {
  to = "";
  if (!strcmp(s, "-")) return true;
  const size_t n = strlen(s);
  if (n % 2 || n > 2 * most) return false;
  for (size_t i = 0; i < n; i += 2) {
    const char b[3] = {s[i], s[i + 1], 0};
    char *end;
    const char c = (char)strtoul(b, &end, 16);
    if (end != b + 2 || !c) return false;
    to += c;
  }
  return true;
}

// "wifi", "wifi sleep on|off", "wifi scan", "wifi join <ssid hex> <password hex or ->", "wifi forget"
static void command(char *args) {
  while (*args == ' ') args++;
  if (!*args) return printWifi();
  if (!strcmp(args, "sleep on") || !strcmp(args, "sleep off")) {
    saveSleep(!strcmp(args, "sleep on"));
    return printWifi();
  }
  if (source != USB) {
    out.println("#ERR the WiFi network can only be changed over USB");
    return;
  }
  char *save = nullptr;
  const char *what = strtok_r(args, " ", &save);
  if (!strcmp(what, "scan")) {
    radio(true);
    if (state == JOINING || state == FAILED) WiFi.disconnect();  // no scan during an attempt
    WiFi.scanDelete();
    searching = false;
    scanning = WiFi.scanNetworks(true) != WIFI_SCAN_FAILED;
    if (!scanning) out.println("#NETS n=0 error=1");
  } else if (!strcmp(what, "join")) {
    const char *s = strtok_r(nullptr, " ", &save), *p = strtok_r(nullptr, " ", &save);
    String newSsid, newPass;
    if (!s || !p || !unhex(s, newSsid, 32) || !unhex(p, newPass, 64) || !newSsid.length()) {
      out.println("#ERR bad WiFi name or password");  // never repeat what was sent
      return;
    }
    dropClient("the board changes its WiFi network");
    ssid = newSsid;
    pass = newPass;
    lastIp = "";
    trial = true;
    radio(true);
    attempts = 0;
    state = JOINING;
    printWifi();
    join();
  } else if (!strcmp(what, "forget")) {
    dropClient("the board leaves the WiFi network");
    saveNetwork(true);
    searching = false;
    radio(false);
    ssid = pass = lastIp = "";
    trial = false;
    state = OFF;
    printWifi();
  } else {
    out.println("#ERR unknown wifi command");
  }
}

static void reportScan() {
  const int n = WiFi.scanComplete();
  if (n == WIFI_SCAN_RUNNING) return;
  scanning = false;
  int shown = 0;
  for (int i = 0; i < n; i++) {
    bool repeat = !WiFi.SSID(i).length();
    for (int k = 0; k < i && !repeat; k++) repeat = WiFi.SSID(k) == WiFi.SSID(i);  // strongest comes first
    if (repeat) continue;
    const wifi_auth_mode_t a = WiFi.encryptionType(i);
    const char *sec = a == WIFI_AUTH_OPEN ? "open"
                      : a == WIFI_AUTH_WPA2_ENTERPRISE || a == WIFI_AUTH_WPA3_ENTERPRISE ||
                              a == WIFI_AUTH_WPA2_WPA3_ENTERPRISE || a == WIFI_AUTH_WPA3_ENT_192 ||
                              a == WIFI_AUTH_WPA_ENTERPRISE
                          ? "enterprise"
                          : "password";
    out.printf("#NET rssi=%d sec=%s ssid=", (int)WiFi.RSSI(i), sec);
    printHex(WiFi.SSID(i));
    out.println();
    shown++;
  }
  out.printf("#NETS n=%d error=%d\n", shown, n < 0);
  WiFi.scanDelete();
  if (state == JOINING || state == FAILED) join();
}

static void watchNetwork() {
  if (scanning) return reportScan();
  const bool usb = usbInUse();
  if (usb || state == OFF) pause();
  if (!usb && state == PAUSED) {
    radio(true);
    attempts = 0;
    state = JOINING;
    join();
  }
  if (state == OFF || state == PAUSED) return;
  if (searching) return connect();
  const uint32_t now = millis();
  if (up) {
    attempts = 0;
    rejoin = false;
    if (trial && state != CONNECTED) {
      saveNetwork();
      trial = false;
    }
    if (state != CONNECTED) lastIp = WiFi.localIP().toString();
    setState(CONNECTED);
  } else if (state == CONNECTED) {  // lost it; the core tries again by itself
    joinStart = now;
    rejoin = true;
    setState(JOINING);
  } else if (rejoin) {
    if (now - joinStart > REJOIN_MS) join();
  } else if (now - joinStart > JOIN_MS) {
    if (trial) {
      setState(FAILED);
      loadNetwork();  // back to the network that worked before, if there is one
      if (!ssid.length()) {
        state = OFF;
        return;  // the radio goes off with the next call
      }
    } else {
      setState(FAILED);
    }
    if (usb) return pause();
    state = JOINING;
    join();
  }
}

// ---- sockets ----
static void openSockets() {
  sockaddr_in a = {};
  a.sin_family = AF_INET;
  a.sin_port = htons(PORT);
  a.sin_addr.s_addr = htonl(INADDR_ANY);
  int yes = 1;
  server = socket(AF_INET, SOCK_STREAM, 0);
  setsockopt(server, SOL_SOCKET, SO_REUSEADDR, &yes, sizeof(yes));
  if (bind(server, (sockaddr *)&a, sizeof(a)) || listen(server, 2)) {
    close(server);
    server = -1;
    return;
  }
  fcntl(server, F_SETFL, O_NONBLOCK);
  finder = socket(AF_INET, SOCK_DGRAM, 0);
  if (bind(finder, (sockaddr *)&a, sizeof(a))) {
    close(finder);
    finder = -1;
  } else {
    fcntl(finder, F_SETFL, O_NONBLOCK);
  }
}

// A new connection only takes over once it has sent a command. Otherwise anything that knocks on
// the port (a network scan) would end a running measurement.
static void acceptClient() {
  char b[80];
  if (candidate < 0) {
    candidate = accept(server, nullptr, nullptr);
    if (candidate < 0) return;
    candidateSince = millis();
    fcntl(candidate, F_SETFL, O_NONBLOCK);
    hello(b, sizeof(b));
    send(candidate, b, strlen(b), MSG_DONTWAIT);
    return;
  }
  char c;
  const int n = recv(candidate, &c, 1, MSG_PEEK | MSG_DONTWAIT);
  if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK) && millis() - candidateSince < 3000) return;
  if (n != 1 || c < 'a' || c > 'z') return dropCandidate();  // all commands start with a small letter
  dropClient("another viewer has connected");
  const int fd = client = candidate;
  candidate = -1;
  greeted = false;
  int on = 1, idle = 5, every = 2, tries = 3;
  setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &on, sizeof(on));
  setsockopt(fd, SOL_SOCKET, SO_KEEPALIVE, &on, sizeof(on));
  setsockopt(fd, IPPROTO_TCP, TCP_KEEPIDLE, &idle, sizeof(idle));
  setsockopt(fd, IPPROTO_TCP, TCP_KEEPINTVL, &every, sizeof(every));
  setsockopt(fd, IPPROTO_TCP, TCP_KEEPCNT, &tries, sizeof(tries));
  setRadio();
}

static void answerSearch() {
  char b[80];
  sockaddr_in from = {};
  socklen_t len = sizeof(from);
  const int n = recvfrom(finder, b, sizeof(b) - 1, MSG_DONTWAIT, (sockaddr *)&from, &len);
  if (n < 7 || memcmp(b, "ISOBAR?", 7)) return;
  hello(b, sizeof(b));
  sendto(finder, b, strlen(b), MSG_DONTWAIT, (sockaddr *)&from, len);
}

// The first command decides what happens to samples that are still waiting. True if it is used up.
static bool greet(const char *line) {
  greeted = true;
  const bool resume = !strcmp(line, "resume");
  if (streaming && owner == NET) {
    if (resume) {
      sendNow("#RESUME 1\n");
      backlog.rewind();
      return true;
    }
    streaming = false;
  }
  backlog.clear();
  if (resume) sendNow("#RESUME 0\n");
  return resume;
}

static void readClient() {
  static char line[320];
  static size_t len = 0;
  static int of = -1;
  if (of != client) {
    len = 0;
    of = client;
  }
  char b[256];
  const int n = recv(client, b, sizeof(b), MSG_DONTWAIT);
  if (n == 0 || (n < 0 && errno != EAGAIN && errno != EWOULDBLOCK)) return dropClient();
  for (int i = 0; i < n && client >= 0; i++) {
    if (b[i] != '\n' && b[i] != '\r') {
      if (len < sizeof(line) - 1) line[len++] = b[i];
      continue;
    }
    line[len] = 0;
    if (len && (greeted || !greet(line))) run(NET, line);
    len = 0;
    burst = true;  // answer at once
  }
  if (client < 0) of = -1;
}

static void sendBacklog() {
  static uint32_t last = 0;
  if (radioSleep) {
    if (!burst && millis() - last < BURST_MS) return;
    burst = true;
  } else if (!burst && backlog.waiting() < PACKET && millis() - last < SEND_MS) {
    return;
  }
  for (uint8_t i = 0; i < 2 && backlog.waiting(); i++) {
    uint32_t n;
    const uint8_t *d = backlog.next(n);
    const int k = send(client, d, min(n, 2 * PACKET), MSG_DONTWAIT);
    if (k < 0 && errno != EAGAIN && errno != EWOULDBLOCK && errno != ENOMEM) return dropClient();
    if (k <= 0) return;
    last = millis();
    backlog.sent(k);
  }
  if (!backlog.waiting()) burst = false;
}

static void begin(void (*handler)(char *)) {
  handle = handler;
  uint8_t mac[6];
  esp_read_mac(mac, ESP_MAC_WIFI_STA);
  snprintf(id, sizeof(id), "%02X%02X%02X%02X%02X%02X", mac[0], mac[1], mac[2], mac[3], mac[4], mac[5]);
  backlog.begin();
  char host[16];
  snprintf(host, sizeof(host), "isobar-%s", id + 6);
  WiFi.setHostname(host);
  WiFi.persistent(false);  // the network is kept in our own settings, once it has worked
  WiFi.onEvent(
      [](arduino_event_id_t, arduino_event_info_t info) {
        up = false;
        if (info.wifi_sta_disconnected.reason != WIFI_REASON_ASSOC_LEAVE)  // that was our own doing
          reason = info.wifi_sta_disconnected.reason;
      },
      ARDUINO_EVENT_WIFI_STA_DISCONNECTED);
  WiFi.onEvent([](arduino_event_id_t, arduino_event_info_t) { up = true; }, ARDUINO_EVENT_WIFI_STA_GOT_IP);
  loadNetwork();
  if (ssid.length()) {
    radio(true);
    state = JOINING;
    join();
  }
}

// Call often. justSampled: a sample was read a moment ago, so there is time until the next one.
static void poll(bool justSampled) {
  static uint32_t last = 0, lastSlow = 0, lastLink = 0;
  const uint32_t now = millis();
  if (!justSampled && now - last < 5) return;
  last = now;
  if (client >= 0) readClient();
  if (client >= 0 && greeted) {
    if (now - lastLink >= 1000) {  // sign of life; the viewer reconnects when it stops
      lastLink = now;
      char b[64];
      const int n = snprintf(b, sizeof(b), "#LINK rssi=%d waiting=%lu\n", (int)WiFi.RSSI(), (unsigned long)backlog.waiting());
      backlog.put((const uint8_t *)b, n, 0);
    }
    sendBacklog();
  }
  if (now - lastSlow < 100) return;
  lastSlow = now;
  watchNetwork();
  if (state != CONNECTED) return;
  if (server < 0) openSockets();
  if (server >= 0) acceptClient();
  if (finder >= 0) answerSearch();
}

}  // namespace net

using net::out;

#endif
