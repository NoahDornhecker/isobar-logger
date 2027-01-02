package isobarlogger.core

import java.io.BufferedOutputStream
import java.io.File
import java.io.FileOutputStream
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledFuture
import java.util.concurrent.TimeUnit

/** A board on USB. id: what the app calls the port; name: what the system says about it. */
class UsbPort(val id: String, val name: String, val boardId: String)

/** What the engine needs from the system it runs on. */
interface Platform : SocketBinder {
    val scratch: File?  // for the memory-mapped samples
    val prefsFile: File
    val defaultFolder: File
    /** "Documents/…" as shown in the app -> the folder; null if files cannot go there. */
    fun folder(path: String): File?
    /** Where a folder is, as text. */
    fun label(folder: File): String = "Documents/" + folder.name
    fun usbPorts(): List<UsbPort>
    /** Asks for permission to use the port if necessary, then calls back (from any thread). */
    fun prepareUsb(port: String, done: (Boolean) -> Unit)
    fun usbLink(port: String): SerialLink
    /** Connected or not: keeps the app running in the background while it is. */
    fun onActive(active: Boolean)
    /** One line about the running measurement, every few seconds. */
    fun onProgress(title: String, text: String)
    fun onAlarm(text: String?, started: Boolean, sound: Boolean)
    fun discover(): List<FoundBoard> = discoverBoards(this)
}

/** The whole logger without its user interface (port of MainWindow in gui/isobar_logger.py). All state is guarded by `this`. */
class Engine(private val platform: Platform) : ReaderListener {
    private val prefs = Prefs(platform.prefsFile)
    private val arena = Arena(platform.scratch)
    private val timer = Executors.newSingleThreadScheduledExecutor { r -> Thread(r, "engine").also { it.isDaemon = true } }

    // samples: sensor 1 (+ dp12, pavg) and sensor 2
    var stores = arrayOf(DataStore(arena), DataStore(arena))
        private set
    val st get() = stores[0]
    val st2 get() = stores[1]
    var info: Map<String, String> = emptyMap()
        private set
    var info2: Map<String, String> = mapOf("sensor" to "off")
        private set
    private val lsb = arrayOf(doubleArrayOf(1.0, 1.0, 0.0), doubleArrayOf(1.0, 1.0, 0.0))  // p, T, H per sensor
    var time = TimeBase()
        private set
    private val lastSeq = longArrayOf(-1, -1, -1)
    private val lost = longArrayOf(0, 0, 0)  // lines lost on USB or WiFi
    private val dropouts = arrayOf(Dropouts(), Dropouts())
    private var diffDone = 0  // sensor 1 samples that have p - p2 filled in
    var p2Offset = prefs.num("p2_offset", 0.0)  // subtracted from p - p2
        private set

    // connection
    private var reader: Reader? = null
    private var preparing = false  // waiting for the permission to use the port
    var port = prefs.str("port", "")
        private set
    var board = Pair("", "")  // ID and name of the board connected now or last
        private set
    private var boards = LinkedHashMap<String, String>()  // boards the samples in memory come from
    var detected = "bmp581"  // for the option lists when the sensor is on auto
        private set
    private var pendingInfos = 0
    private var clearOnNextInfo = false
    private var changedSinceApply = false
    private var wifiAsked = false
    private val lastBatch = doubleArrayOf(0.0, 0.0, 0.0)  // monotonic, 0: none yet
    private var connectedAt = 0.0
    private var linkLost: String? = null
    val wifi = WifiPanel { id -> prefs.map("wifi_boards").map(id).str("address", "") }
    private val foundOnBus = LinkedHashMap<String, List<String>>()
    private var foundWifi: List<FoundBoard> = emptyList()
    var searchingBoards = false
        private set

    // settings
    var settings: Map<String, Any?> = defaultSettings().also { it.putAll(prefs.map("sensor_settings")) }
        private set
    var clearOnApply = prefs.bool("clear_on_apply", true)
    var alarmsCfg: Map<String, Any?> = defaultAlarms().also { it.putAll(prefs.map("alarms")) }
        private set
    var lecoCfg: Map<String, Any?> = defaultLeco().also { it.putAll(prefs.map("leco")) }
        private set
    var detect = prefs.map("events").bool("detect", true)
        private set

    // parts
    val recorder = AutoSaver({ platform.defaultFolder }, { platform.folder(it) })
    private val detector = EventDetector(prefs.map("events").num("threshold", EventDetector.DEFAULT_THRESHOLD))
    val events = ArrayList<Event>()
    private var eventId = 0L
    private val alarms = AlarmMonitor()
    private var pulseAlarm = Pair(0.0, "")
    val leco = LecoPublisher()
    private var publishing: ScheduledFuture<*>? = null
    private val published = intArrayOf(0, 0, 0)  // samples already published: dp12, sensor 1, sensor 2

    // shown in the app
    var status = "Not connected"
        private set
    var sensorText = "Not connected"
        private set
    var busy = ""  // opening or saving
        private set
    private var saving = false
    private val toasts = ArrayList<Pair<Long, String>>()
    private var toastId = 0L
    /** Goes up when something changed that the app does not get with every frame. */
    @Volatile
    var revision = 1L
        private set
    var eventRevision = 1L
        private set
    var dataRevision = 1L  // the data was replaced: plots go back to showing everything
        private set
    var analysisResult: LinkedHashMap<String, Any?>? = null
        private set
    var analysisData: AnalysisResult? = null
        private set
    var analysisId = 0
        private set
    private var analysing = false

    init {
        for (s in stores) s.setFilters(filters().first, filters().second)
        recorder.configure(prefs.map("recording"))
        every(1000) { record() }
        every(250) { detectPulses() }
        every(500) { checkAlarms() }
        every(5000) { reportProgress() }
        if (lecoCfg.bool("enabled", false)) startLeco()
    }

    private fun every(ms: Long, job: () -> Unit): ScheduledFuture<*> = timer.scheduleWithFixedDelay({
        try {
            synchronized(this) { job() }
        } catch (e: Throwable) {  // never let one of the helpers stop the recording
            synchronized(this) { toast("Internal error: ${e.javaClass.simpleName} ${e.message ?: ""}") }
        }
    }, ms, ms, TimeUnit.MILLISECONDS)

    private fun changed() {
        revision++
    }

    @Synchronized
    fun toast(text: String) {
        toasts.add(Pair(++toastId, text))
        if (toasts.size > 20) toasts.removeAt(0)
    }

    fun toastsAfter(id: Long): List<Pair<Long, String>> = toasts.filter { it.first > id }

    val connected get() = reader != null || preparing

    // ---- connection ----

    @Synchronized
    fun connect(name: String) {
        val p = name.trim()
        if (p.isEmpty() || connected) return
        if (busy.isNotEmpty() && !saving) return toast("Still opening a recording.")
        port = p
        prefs.put("port", p)
        record()  // rows so far belong to the board connected before
        status = "Connecting to ${portLabel(p)}"
        when {
            p == SIM_PORT -> begin(p, "", "")
            isUsb(p) -> {
                preparing = true
                changed()
                platform.prepareUsb(p) { ok ->
                    synchronized(this) {
                        if (preparing) {
                            preparing = false
                            if (ok) begin(p, platform.usbPorts().firstOrNull { it.id == p }?.boardId ?: "", "usb")
                            else {
                                status = "No permission to use the board on USB"
                                changed()
                            }
                        }
                    }
                }
            }
            isAddress(p) -> begin(p, knownWifi().entries.firstOrNull { it.value.str("address", "") == p }?.key ?: "", "wifi")
            else -> {
                status = "“$p” is not a network address"
                changed()
            }
        }
    }

    private fun begin(p: String, boardId: String, link: String) {
        setBoard(boardId)
        wifiAsked = false
        wifi.setLink(link)
        connectedAt = monoS()
        lastBatch.fill(0.0)
        linkLost = null
        foundOnBus.clear()
        resetStream()
        prefs.put("sensor_settings", settings)
        val config = configCommands(settings)
        val init = config + listOf("scan", "s")
        reader = when (link) {
            "" -> SimReader(init, this)
            "usb" -> SerialReader(portLabel(p), platform.usbLink(p), init, this)
            else -> WifiReader(p, config, init, boardId, this, platform, { platform.discover() })
        }
        platform.onActive(true)
        reader!!.start()
        changed()
    }

    fun disconnect() {
        val r: Reader?
        synchronized(this) {
            preparing = false
            r = reader
            r?.requestStop()
        }
        r?.join(4000)  // not under the lock: its last rows still come in
        synchronized(this) {
            if (reader === r) ended(null)
            linkLost = null  // stopped on purpose
            checkAlarms()
        }
    }

    private fun ended(message: String?) {
        wifi.setLink("")
        reader = null
        status = message ?: "Not connected"
        sensorText = "Not connected"
        record()
        platform.onActive(false)
        changed()
    }

    @Synchronized
    override fun onEnded(r: Reader, error: String?) {
        if (r !== reader) return
        if (error != null && lastBatch[1] + lastBatch[2] > 0) linkLost = portLabel(port)  // was streaming: the link broke
        ended(error)
        checkAlarms()
    }

    @Synchronized
    override fun onLinked(r: Reader, up: Boolean, address: String) {
        if (r !== reader) return
        if (up) {
            linkLost = null
            if (info["ok"] == "1") showStreaming()
        } else {
            linkLost = address
            status = "WiFi connection to $address lost. Trying again …"
        }
        changed()
    }

    @Synchronized
    override fun onSignal(r: Reader, rssi: Int) {
        if (r !== reader) return
        wifi.signal(rssi)
        changed()
    }

    /** Goes on over WiFi with the board that is connected by USB. */
    fun switchToWifi() {
        val address = synchronized(this) { wifi.address }
        if (address.isEmpty()) return
        disconnect()
        connect(address)
    }

    @Synchronized
    fun send(cmd: String) {
        val r = reader
        if (r == null) toast("Connect first.") else r.send(cmd)
    }

    private fun setBoard(id: String) {
        board = Pair(id, boardNames().str(id, ""))
        recorder.board = board
        if (st.n == 0 && st2.n == 0) boards = LinkedHashMap()
        if (id.isNotEmpty()) boards[id] = board.second
        changed()
    }

    fun boardNames(): Map<String, Any?> = prefs.map("boards")
    fun knownWifi(): Map<String, Map<String, Any?>> = prefs.map("wifi_boards").let { m -> m.mapValues { m.map(it.key) } }
    val dataBoards: Map<String, String> get() = boards

    @Synchronized
    fun nameBoard(text: String) {
        val name = BoardNames.clean(text)
        val (id, old) = board
        if (id.isEmpty() || name == old) return
        val all = LinkedHashMap(boardNames())
        if (name.isNotEmpty() && all.any { it.key != id && lower(it.value.toString()) == lower(name) }) {
            toast("Another board is already called “$name”.")
            changed()
            return
        }
        record()  // rows so far go to the file with the old name
        all.remove(id)
        if (name.isNotEmpty()) all[id] = name
        prefs.put("boards", all)
        setBoard(id)
        if (reader != null && info["ok"] == "1") showStreaming()
    }

    private fun rememberWifi(id: String, address: String, type: String) {
        if (id.isEmpty() || address.isEmpty()) return
        val all = LinkedHashMap<String, Any?>()
        // an address belongs to one board only: forget who had it before
        for ((k, v) in knownWifi()) if (v.str("address", "") != address || k == id) all[k] = v
        all[id] = obj("address" to address, "board" to type)
        prefs.put("wifi_boards", all)
    }

    private fun showStreaming() {
        if (port == SIM_PORT) {
            status = "Streaming from the simulator"
            return
        }
        val what = listOf(board.second, boardName(info["board"])).filter { it.isNotEmpty() }.joinToString(", ")
        status = "Streaming from ${portLabel(port)}" + if (what.isEmpty()) "" else " ($what)"
    }

    fun isUsb(p: String) = p.startsWith("usb:")
    fun portLabel(p: String): String = if (isUsb(p)) "USB" else if (p == SIM_PORT) "the simulator" else p

    /** Looks for boards on the network, in its own thread. */
    @Synchronized
    fun searchBoards() {
        if (searchingBoards) return
        searchingBoards = true
        changed()
        Thread({
            val found = try {
                platform.discover()
            } catch (e: Exception) {
                emptyList<FoundBoard>()
            }
            synchronized(this) {
                searchingBoards = false
                for (b in found) {
                    val old = knownWifi()[b.id]?.str("address", "")
                    if (old != null && old != b.address && reader == null && port == old) port = b.address
                    rememberWifi(b.id, b.address, b.board)
                }
                foundWifi = found
                changed()
            }
        }, "search").start()
    }

    /** A board was plugged in or pulled out. */
    @Synchronized
    fun portsChanged() = changed()

    fun answered(address: String) = foundWifi.any { it.address == address }

    // ---- settings ----

    @Synchronized
    fun applySettings(s: Map<String, Any?>, clear: Boolean) {
        settings = defaultSettings().also { it.putAll(s) }
        clearOnApply = clear
        prefs.put("sensor_settings", settings)
        prefs.put("clear_on_apply", clear)
        changed()
        val r = reader ?: return toast("Settings saved. They are sent when you connect.")
        clearOnNextInfo = clear
        pendingInfos = 3  // #INFO2 (released), #INFO, #INFO2
        changedSinceApply = false
        val config = configCommands(settings)
        if (r is WifiReader) r.config = config
        for (c in config) r.send(c)
    }

    @Synchronized
    fun scanBus() {
        foundOnBus.clear()
        changed()
        send("scan")
    }

    val found: List<String> get() = foundOnBus.values.flatten()
    val scanned: Boolean get() = foundOnBus.isNotEmpty()

    fun filters(): Pair<Double, Double> = prefs.map("filters").let { Pair(it.num("lp_s", 0.1), it.num("hp_s", 10.0)) }

    @Synchronized
    fun setFilters(low: Double, high: Double) {
        prefs.put("filters", obj("lp_s" to low, "hp_s" to high))
        for (s in stores) s.setFilters(low, high)
        changed()
    }

    @Synchronized
    fun setRecording(cfg: Map<String, Any?>) {
        val folder = cfg.str("folder", "").trim()
        if (folder.isNotEmpty() && platform.folder(folder) == null) {
            toast("Files can go to a folder in Documents or Download, e.g. “Documents/Isobar logs”.")
            changed()
            return
        }
        prefs.put("recording", cfg)
        record()  // rows so far
        // Start with what comes from now on: what came while saving was off stays out of the files.
        if (cfg.bool("enabled", true) && !recorder.enabled) recorder.skip(st.n, st2.n)
        recorder.configure(cfg)
        record()
        changed()
    }

    @Synchronized
    fun setAlarms(cfg: Map<String, Any?>) {
        alarmsCfg = defaultAlarms().also { it.putAll(cfg) }
        prefs.put("alarms", alarmsCfg)
        checkAlarms()
        changed()
    }

    @Synchronized
    fun setEvents(on: Boolean, threshold: Double) {
        detect = on
        detector.threshold = Math.max(0.2, Math.min(1000.0, threshold))
        prefs.put("events", obj("detect" to on, "threshold" to detector.threshold))
        changed()
    }

    val threshold get() = detector.threshold

    @Synchronized
    fun setLeco(cfg: Map<String, Any?>) {
        lecoCfg = defaultLeco().also { it.putAll(cfg) }
        prefs.put("leco", lecoCfg)
        publishing?.cancel(false)
        publishing = null
        if (lecoCfg.bool("enabled", false)) startLeco() else leco.stop()
        changed()
    }

    private fun startLeco() {
        published[0] = diffDone  // only new data
        published[1] = st.n
        published[2] = st2.n
        leco.start(lecoCfg)
        val us = Math.max((1e6 / Math.max(lecoCfg.num("rate", 50.0), 0.1)).toLong(), 5000L)
        publishing = timer.scheduleAtFixedRate({
            try {
                synchronized(this) { publish() }
            } catch (e: Throwable) {
            }
        }, us, us, TimeUnit.MICROSECONDS)
    }

    /** Free-form settings of the user interface (plots, theme). */
    @Synchronized
    fun putUi(key: String, value: Any?) = prefs.put("ui_$key", value)

    fun ui(key: String): Any? = prefs.get("ui_$key")

    // ---- data from the board ----

    private fun resetStream() {
        // Continue the time axis after the stored data (reconnected without clearing).
        val end = DataStore.fmax(st.last(C_T), st2.last(C_T))
        time = if (end.isNaN()) TimeBase() else TimeBase(end, time.midnight)
        lastSeq.fill(-1)
        lost.fill(0)
        dropouts[0].reset(st.n)
        dropouts[1].reset(st2.n)
        diffDone = st.n
        published[0] = diffDone
        published[1] = st.n
        published[2] = st2.n
    }

    val running2 get() = info2["ok"] == "1"
    /** A second sensor is running, or its data is still stored. */
    val hasSensor2 get() = running2 || st2.n > 0
    val humidity get() = info["ok"] == "1" && lsb[0][2] > 0 && toInt(info["osr_h"]) > 0

    private fun infoReceived(change: Boolean) {
        changedSinceApply = changedSinceApply or change
        if (pendingInfos > 0 && --pendingInfos > 0) return
        if (clearOnNextInfo && changedSinceApply) {  // one recording holds a single configuration
            if (saveRest() > 0) toast("Not cleared: auto-save failed, and the samples so far are only in memory.") else clearData()
        }
        clearOnNextInfo = false
        changedSinceApply = false
    }

    private fun describe(): String {
        var t = if (info["ok"] != "1") "No sensor answering"
        else "${sensorWhere(info)}\nOSR ${osrText(info)}, IIR ${info["iir"]}, ${info["conv_ms"]} ms per conversion"
        if (running2) t += "\nSensor 2: ${sensorWhere(info2)}"
        return t
    }

    @Synchronized
    override fun onMessage(r: Reader, line: String) {
        if (r !== reader) return
        when {
            line.startsWith("#INFO") -> {
                record()  // rows so far belong to the old sensor description (file header)
                val second = line.startsWith("#INFO2")
                val new = parseKv(line)
                val old = if (second) info2 else info
                val change = new.any { old[it.key] != it.value }
                val l = lsb[if (second) 1 else 0]
                l[0] = toDouble(new["p_lsb"], 1.0)
                l[1] = toDouble(new["T_lsb"], 1.0)
                l[2] = toDouble(new["H_lsb"], 0.0)
                if (second) {
                    info2 = new
                } else {
                    info = new
                    val name = lower(new["sensor"] ?: "")
                    if (new["ok"] == "1") {
                        if (SPECS.containsKey(name)) detected = name
                        showStreaming()
                    } else {
                        status = "Connected, but no sensor answers. Check wiring and settings."
                    }
                }
                sensorText = describe()
                infoReceived(change)
                if (!second && new["board"] in WIFI_BOARDS && !wifiAsked) {
                    wifiAsked = true
                    send("wifi")
                }
            }
            line.startsWith("#HELLO") -> {  // WiFi: which board this is
                val kv = parseKv(line)
                val id = kv["id"] ?: ""
                val address = (r as? WifiReader)?.address ?: ""
                rememberWifi(id, address, kv["board"] ?: "")
                if (address.isNotEmpty() && address != port) {  // it has moved
                    port = address
                    prefs.put("port", address)
                }
                if (id != board.first) setBoard(id)
            }
            line.startsWith("#RESTART") -> {  // the board was switched off meanwhile: new run
                record()
                time.newRun()
                lastSeq.fill(-1)
            }
            line.startsWith("#WIFI") || line.startsWith("#NET") -> {
                val kv = wifi.received(line)
                if (kv != null) {
                    val id = kv["id"] ?: ""
                    if (id.isNotEmpty() && board.first.isEmpty()) setBoard(id)
                    if (kv["state"] == "connected") rememberWifi(id, addressText(kv["ip"] ?: "", kv["port"]), info["board"] ?: "")
                }
            }
            line.startsWith("#FOUND") -> {
                val parts = line.trim().split(' ').filter { it.isNotEmpty() }
                if (parts.size > 1) foundOnBus[parts[1]] = parts.subList(2, parts.size).map {
                    it.replace("bmp", "BMP").replace("bme", "BME").replace("@", " at ")
                }
            }
            line.startsWith("#ERR") -> {
                val m = line.substring(4).trim()
                if (m.isNotEmpty()) status = upper(m.substring(0, 1)) + m.substring(1)
            }
            else -> return
        }
        changed()
    }

    @Synchronized
    override fun onBatch(r: Reader, ch: Int, rows: LongArray, m: Int) {
        if (r !== reader || m == 0) return
        lastBatch[ch] = monoS()
        // The firmware restarted streaming (numbers start again): new run for both sensors.
        if (lastSeq[ch] >= 0 && rows[0] < lastSeq[ch]) {
            time.newRun()
            lastSeq.fill(-1)
        }
        val raw = LongArray(m) { rows[it * ROW + 1] }
        val t = DoubleArray(m)
        val dt = DoubleArray(m)
        time.unwrap(ch, raw, m, t, dt)
        var prev = lastSeq[ch]
        for (i in 0 until m) {
            val s = rows[i * ROW]
            if (prev >= 0 && s > prev + 1) lost[ch] += s - prev - 1
            prev = s
        }
        lastSeq[ch] = prev
        val l = lsb[ch - 1]
        val rh = if (l[2] > 0) DoubleArray(m) { rows[it * ROW + 4].let { h -> if (h >= 0) h * l[2] else Double.NaN } } else null
        stores[ch - 1].append(t, DoubleArray(m) { rows[it * ROW + 2] * l[0] }, DoubleArray(m) { rows[it * ROW + 3] * l[1] }, rh, dt,
            DoubleArray(m) { rows[it * ROW].toDouble() }, m)
        updateDiff()
        if (arena.full) dropOldest()
    }

    /** The phone's storage is nearly full: make room for new samples. */
    private fun dropOldest() {
        val k = Math.max(CHUNK, st.n / 10)
        val t = st.get(C_T, Math.min(k, st.n - 1))
        val n = trim(k, if (st2.n > 0) st2.indexAt(t) else 0)
        if (n > 0) toast("The phone is nearly full: the oldest samples were removed from memory" +
            if (recorder.error != null) ", although auto-save could not save them." else ".")
    }

    /** Fills dp12 = p - p2 and pavg for the sensor 1 samples that sensor 2 already covers. */
    private fun updateDiff() {
        val n2 = st2.n
        if (n2 < 2) return
        val end = st2.last(C_T)
        val a = diffDone
        val d = DoubleArray(Math.min(st.n - a, 65536))
        val avg = DoubleArray(d.size)
        var k = 0
        if (d.isEmpty() || st.get(C_T, a) > end) return
        var j = Math.max(1, Math.min(n2 - 1, st2.indexAt(st.get(C_T, a))))
        while (k < d.size) {
            val t = st.get(C_T, a + k)
            if (t > end) break
            while (j < n2 - 1 && st2.get(C_T, j) < t) j++
            val t0 = st2.get(C_T, j - 1)
            val t1 = st2.get(C_T, j)
            if (t < t0 || t1 - t0 > DIFF_MAX_GAP_S) {
                d[k] = Double.NaN
                avg[k] = Double.NaN
            } else {
                val p1 = st.get(C_P, a + k)
                val q = st2.get(C_P, j - 1)
                d[k] = p1 - (q + (st2.get(C_P, j) - q) * (t - t0) / (t1 - t0)) - p2Offset
                avg[k] = p1 - 0.5 * d[k]  // (p + p2 + offset) / 2
            }
            k++
        }
        if (k == 0) return
        st.put(C_DP12, a, d, k)
        st.put(C_PAVG, a, avg, k)
        diffDone += k
        if (k == d.size && diffDone < st.n) updateDiff()
    }

    /** Zeroes p - p2 now (median of the last 10 s), or goes back to no offset. */
    @Synchronized
    fun zeroOffset(zero: Boolean) {
        var delta = -p2Offset
        if (zero) {
            if (diffDone == 0) return toast("No p − p2 yet: both sensors need to deliver data.")
            val a = Math.min(st.indexAt(st.get(C_T, diffDone - 1) - 10.0), diffDone - 1)
            delta = median(st.slice(C_DP12, a, diffDone))
            if (delta.isNaN()) return toast("No p − p2 in the last 10 s.")
        }
        p2Offset += delta
        if (Math.abs(p2Offset) < 1e-9) p2Offset = 0.0
        prefs.put("p2_offset", p2Offset)
        var i = 0
        while (i < diffDone) {
            val k = Math.min(CHUNK, diffDone - i)
            val d = st.slice(C_DP12, i, i + k)
            val v = st.slice(C_PAVG, i, i + k)
            for (q in 0 until k) {
                d[q] -= delta
                v[q] += 0.5 * delta
            }
            st.put(C_DP12, i, d, k)
            st.put(C_PAVG, i, v, k)
            i += k
        }
        toast(if (p2Offset != 0.0) "p − p2 offset: ${fix(p2Offset, 3, true)} Pa" else "p − p2 without offset")
        changed()
    }

    // ---- recording ----

    /** Hands the new rows to the file writer and applies the memory limit. `now`: after an error, try again at once. */
    private fun record(now: Boolean = false) {
        recorder.write(stores, arrayOf(info, info2), time.midnight, now)
        updateGaps()
        val keepH = recorder.cfg.num("keep_h", 0.0)
        // only while recording live: an opened record is shown whole
        if (!recorder.enabled || keepH <= 0 || st.n == 0 || reader == null) return
        val cut = st.last(C_T) - keepH * 3600
        trim(Math.min(st.indexAt(cut), recorder.synced(1)), if (st2.n > 0) Math.min(st2.indexAt(cut), recorder.synced(2)) else 0)
    }

    /** Hands over everything and waits until it is in the files, but at most a second without progress. Returns how many
     *  samples and events are still missing (0 with auto-save off). */
    private fun saveRest(): Int {
        fun left() = recorder.missing().let { it.first + it.second }
        record(true)
        var left = left()
        var end = monoS() + 1
        while (left > 0 && monoS() < end) {
            recorder.drain(200)
            if (recorder.stuck) break
            record()
            val before = left
            left = left()
            if (left < before) end = monoS() + 1
        }
        return if (recorder.error == null) 0 else left  // no error: the writer is only busy (compressing)
    }

    private fun trim(k1: Int, k2: Int): Int {
        if (saving) return 0
        val d1 = st.dropFront(k1)
        val d2 = st2.dropFront(k2)
        recorder.shift(1, d1)
        recorder.shift(2, d2)
        diffDone = Math.max(diffDone - d1, 0)
        published[0] = Math.max(published[0] - d1, 0)
        published[1] = Math.max(published[1] - d1, 0)
        published[2] = Math.max(published[2] - d2, 0)
        dropouts[0].shift(d1)
        dropouts[1].shift(d2)
        return d1 + d2
    }

    private fun updateGaps() {
        dropouts[0].update(st)
        dropouts[1].update(st2)
    }

    /** Text for the status line, and the details. */
    fun gaps(): Pair<String, String> {
        updateGaps()
        val text = Dropouts.summary(lost[1] + lost[2], dropouts.toList())
        var more = "Lost lines were numbered by the board, but never arrived over USB or WiFi.\n" +
            "Missed samples were never taken, because the sensor connection hung or the board was busy. They show as spikes in dt."
        for ((i, w) in dropouts.withIndex()) if (!w.lastT.isNaN()) {
            more += "\n\n" + (if (st2.n > 0) "Sensor ${i + 1}: " else "") + "${grouped(w.missed)} missed in ${w.gaps} gap${plural(w.gaps)}, " +
                "longest ${fix(w.longest, 1)} ms, last at ${clockText(time.midnight, w.lastT)} (${fix(w.lastDt, 1)} ms)"
        }
        return Pair(text, more)
    }

    /** The app is not visible and nothing is connected: finish the files, the system may end the app at any time. */
    @Synchronized
    fun idle() {
        if (connected) return
        record()
        recorder.rotate()
    }

    // ---- alarms ----

    private fun alarmConditions(): Map<String, String?> {
        val c = alarmsCfg
        val live = reader != null
        val now = monoS()
        val out = linkedMapOf<String, String?>("pressure" to null, "stopped1" to null, "stopped2" to null, "link" to null, "pulse" to null,
            "saving" to recorder.error?.let { if (live) "Auto-save failed: $it" else null })
        if (c.bool("pressure", false) && live && st.n > 0) {
            val m = meanOf(st.slice(C_P, st.startOfLast(1.0), st.n))
            val lo = c.num("p_min", 95000.0)
            val hi = c.num("p_max", 105000.0)
            if (m < lo) out["pressure"] = "Pressure ${fmtPa(m)} Pa below ${grouped(Math.round(lo))} Pa"
            else if (m > hi) out["pressure"] = "Pressure ${fmtPa(m)} Pa above ${grouped(Math.round(hi))} Pa"
        }
        if (c.bool("stopped", true)) {
            if (live && linkLost == null && now - connectedAt > STOPPED_S + 1) for (ch in 1..2) {
                val i = if (ch == 1) info else info2
                val rate = toDouble(i["rate"])  // fixed rate: allow five sample intervals
                val limit = if (rate > 0) Math.max(STOPPED_S, 5.0 / rate) else STOPPED_S
                if (i["ok"] == "1" && (if (lastBatch[ch] == 0.0) now - connectedAt > limit + 1 else now - lastBatch[ch] > limit))
                    out["stopped$ch"] = "Sensor $ch stopped sending data"
            }
            if (linkLost != null) out["link"] = "Connection to $linkLost lost"
        }
        if (c.bool("pulse", false) && live && now < pulseAlarm.first) out["pulse"] = pulseAlarm.second
        return out
    }

    private fun checkAlarms() {
        val t = st.last(C_T)
        for (c in alarms.update(alarmConditions())) {
            if (!t.isNaN()) addEvent(Event("alarm", t, if (c.started) c.text else "${c.text}: cleared after ${fix(c.lasted, 0)} s"))
            if (c.started) platform.onAlarm(alarms.banner, true, alarmsCfg.bool("sound", false))
            else platform.onAlarm(if (alarms.on) alarms.banner else null, false, false)
        }
    }

    val alarmBanner: String get() = if (alarms.on) alarms.banner else ""
    private val alarmsEnabled get() = alarmsCfg.bool("pressure", false) || alarmsCfg.bool("stopped", false) ||
        alarmsCfg.bool("pulse", false) || recorder.enabled

    // ---- events ----

    private fun detectPulses() {
        if (st.n == 0) return
        if (!detect) return detector.skipTo(st.last(C_T))
        for (e in detector.update(st, if (st2.n > 0) st2 else null)) addEvent(e)
    }

    @Synchronized
    fun addEvent(e: Event, save: Boolean = true) {
        if (e.kind == "pulse" && alarmsCfg.bool("pulse", false) && reader != null && Math.abs(e.peak) >= alarmsCfg.num("pulse_pa", 40.0))
            pulseAlarm = Pair(monoS() + PULSE_SHOW_S, "Pulse ${fix(e.peak, 1, true)} Pa at ${clockText(time.midnight, e.t)}")
        e.id = ++eventId
        var i = events.size  // sorted by time
        while (i > 0 && events[i - 1].t > e.t) i--
        events.add(i, e)
        eventRevision++
        if (save) recorder.addEvent(e, time.midnight)
    }

    @Synchronized
    fun clearEvents() {
        events.clear()
        eventRevision++
    }

    /** Time for a note: that of the newest sample. NaN without data. */
    @Synchronized
    fun noteTime(): Double {
        if (st.n == 0) toast("No data yet: a note needs a time on the record.")
        return st.last(C_T)
    }

    @Synchronized
    fun addNote(t: Double, text: String) {
        if (text.trim().isEmpty() || !isNum(t)) return
        addEvent(Event("note", t, text.trim()))
        toast("Note at ${clockText(time.midnight, t)}: ${text.trim()}")
    }

    // ---- LECO ----

    /** Statistics of the samples since the last message. */
    private fun publish() {
        if (!leco.active) return
        val out = LinkedHashMap<String, Double>()
        fun put(k: String, v: Double) {
            if (isNum(v)) out[k] = v  // nothing for channels without data (e.g. RH of a BMP581)
        }
        val n = st.n
        if (n > published[1]) {
            val p = st.slice(C_P, published[1], n)
            var lo = p[0]
            var hi = p[0]
            for (v in p) {
                lo = Math.min(lo, v)
                hi = Math.max(hi, v)
            }
            val mean = meanOf(p)
            put("p", mean)
            put("p_min", lo)
            put("p_max", hi)
            put("dp", mean - median10())
            put("T", meanOf(st.slice(C_TEMP, published[1], n)))
            put("RH", meanOf(st.slice(C_RH, published[1], n)))
            published[1] = n
        }
        if (st2.n > published[2]) {
            put("p2", meanOf(st2.slice(C_P, published[2], st2.n)))
            put("T2", meanOf(st2.slice(C_TEMP, published[2], st2.n)))
            published[2] = st2.n
        }
        if (diffDone > published[0]) {
            put("dp12", meanOf(st.slice(C_DP12, published[0], diffDone)))
            put("pavg", meanOf(st.slice(C_PAVG, published[0], diffDone)))
            published[0] = diffDone
        }
        if (alarmsEnabled) out["alarm"] = if (alarms.on) 1.0 else 0.0
        leco.publish(out)
    }

    fun lecoVariables(): String {
        val names = arrayListOf("p", "p_min", "p_max", "dp", "T")
        if (humidity) names.add("RH")
        if (running2) names.addAll(listOf("p2", "T2", "dp12", "pavg"))
        if (alarmsEnabled) names.add("alarm")
        val name = lecoCfg.str("name", "").trim().let { if (it.isEmpty()) "IsobarLogger" else it }
        return names.joinToString(", ") { "$name.$it" }
    }

    // ---- live numbers ----

    private var medianAt = 0.0
    private var medianValue = Double.NaN

    /** Median of the last 10 s; it moves slowly, so it is renewed a few times a second only. */
    private fun median10(): Double {
        val now = monoS()
        if (medianValue.isNaN() || now - medianAt > 0.2) {
            medianAt = now
            medianValue = median(st.slice(C_P, st.startOfLast(10.0), st.n))
        }
        return medianValue
    }

    private var live = LinkedHashMap<String, Any?>()
    private var liveAt = 0.0

    /** What the readout and the performance table show. */
    fun liveValues(): Map<String, Any?> {
        if (monoS() - liveAt < 0.09) return live
        liveAt = monoS()
        val v = obj("p" to st.last(C_P), "T" to st.last(C_TEMP), "RH" to st.last(C_RH), "p2" to st2.last(C_P))
        if (diffDone > 0) v["d12"] = median(st.slice(C_DP12, Math.max(diffDone - 500, 0), diffDone))
        if (st.n > 10) {
            val dt = st.slice(C_DT, st.n - 500, st.n)
            val mean = meanSpacing(dt)
            if (mean > 0) {
                val rate = 1e3 / mean
                val m = Math.min(st.n, Math.max(10, (2 * rate).toInt()))  // last ~2 s
                v["rate"] = rate
                val all = meanOf(dt)
                var s = 0.0
                var c = 0
                for (x in dt) if (isNum(x)) {
                    s += (x - all) * (x - all)
                    c++
                }
                v["jitter_us"] = Math.sqrt(s / Math.max(c, 1)) * 1e3
                v["sigma"] = detrendedStd(st.slice(C_T, st.n - m, st.n), st.slice(C_P, st.n - m, st.n))
                v["dp"] = st.last(C_P) - median10()
            }
        }
        live = v
        return v
    }

    private fun reportProgress() {
        if (reader == null) return
        if (st.n == 0) return platform.onProgress(status, "")
        val v = liveValues()
        platform.onProgress(status, "${fmtPa(v.num("p", Double.NaN))} Pa · ${fix(v.num("T", 0.0), 2)} °C · ${fix(v.num("rate", 0.0), 0)} Sa/s" +
            if (alarms.on) " · ALARM" else "")
    }

    // ---- clearing, saving, opening ----

    @Synchronized
    fun clearData() {
        record()  // what is not on disk yet
        recorder.reset()
        detector.reset()
        events.clear()
        eventRevision++
        st.clear()
        st2.clear()
        medianValue = Double.NaN
        liveAt = 0.0
        boards = LinkedHashMap()
        if (reader != null && board.first.isNotEmpty()) boards[board.first] = board.second
        resetStream()
        dataRevision++
        changed()
    }

    fun saveName(): String {
        val tag = if (boards.size == 1) BoardNames.fileTag(boards.values.first()) else ""
        return "${fileStamp()}_${info["sensor"] ?: "BMP"}$tag"
    }

    /** Writes all samples in memory to <name>.csv, with sensor 2 and the events next to it, in the background. */
    @Synchronized
    fun save(name: String, done: (List<File>) -> Unit) {
        if (st.n == 0) return toast("No samples yet. Connect to record some.")
        if (busy.isNotEmpty()) return toast("Still busy: $busy")
        val stem = stripExt(name.trim().replace(Regex("[<>:\"/\\\\|?*\\x00-\\x1f]+"), "-")).trim('.', ' ')
        if (stem.isEmpty()) return toast("Enter a file name.")
        val folder = recorder.folder
        val endings = listOf(".csv", "_sensor2.csv", "_events.csv")
        if ((endings + listOf(".csv.gz")).any { File(folder, stem + it).exists() }) return toast("There is a file called $stem already.")
        val midnight = time.midnight ?: utcMidnight(nowS())
        val head = arrayListOf("saved ${fileStamp()}", kvLine(info))
        val from = boards.map { BoardNames.headerLine(it.key, it.value) }
        head.addAll(from)
        val two = st2.n > 0
        if (two) {
            head.add("sensor2: " + kvLine(info2))
            if (p2Offset != 0.0) head.add("dp12 = p - p2 - ${fix(p2Offset, 4)} Pa (offset zeroed in the viewer)")
        }
        val head2 = arrayListOf(head[0], kvLine(info2))
        head2.addAll(from)
        class Job(val file: File, val header: List<String>, val store: DataStore, val cols: IntArray, val n: Int)
        val jobs = arrayListOf(Job(File(folder, "$stem.csv"), head + listOf(timeLine(midnight), CSV_COLUMNS + if (two) ",dp12_Pa" else ""),
            st, if (two) FILE_COLS + C_DP12 else FILE_COLS, st.n))
        if (two) jobs.add(Job(File(folder, "${stem}_sensor2.csv"), head2 + listOf(timeLine(midnight), CSV_COLUMNS), st2, FILE_COLS, st2.n))
        val log = events.joinToString("") { EventFile.row(it, midnight) }
        val count = events.size
        var total = 0L
        for (j in jobs) total += j.n
        saving = true  // no sample leaves the memory meanwhile
        busy = "Saving …"
        changed()
        Thread({
            val files = ArrayList<File>()
            val message = try {
                folder.mkdirs()
                var written = 0L
                for (j in jobs) {
                    BufferedOutputStream(FileOutputStream(j.file), 1 shl 16).use { out ->
                        out.write(headerText(j.header).toByteArray(Charsets.UTF_8))
                        val b = RowBuffer(out)
                        var i = 0
                        while (i < j.n) {
                            val k = Math.min(16384, j.n - i)
                            val c = synchronized(this) {
                                busy = "Saving … ${100 * written / total} %"
                                if (j.store !== stores[0] && j.store !== stores[1] || j.store.n < j.n)
                                    throw IllegalStateException("the data was cleared meanwhile")
                                Array(j.cols.size) { j.store.slice(j.cols[it], i, i + k) }
                            }
                            for (q in 0 until k) b.row(c, q)
                            i += k
                            written += k
                        }
                        b.flush()
                    }
                    files.add(j.file)
                }
                if (count > 0) {
                    val f = File(folder, "${stem}_events.csv")
                    f.writeBytes((EventFile.HEADER + log).toByteArray(Charsets.UTF_8))
                    files.add(f)
                }
                "Saved ${grouped(jobs[0].n)} samples" + (if (two) " and ${grouped(jobs[1].n)} of sensor 2" else "") +
                    (if (count > 0) ", $count event${plural(count)}" else "") + " as $stem.csv"
            } catch (e: Throwable) {
                "Saving failed: ${e.message ?: e.javaClass.simpleName}"
            }
            synchronized(this) {
                saving = false
                busy = ""
                toast(message)
                changed()
            }
            done(files)
        }, "save").start()
    }

    /** Samples that would be lost by opening a recording. */
    @Synchronized
    fun unsaved(): Int {
        saveRest()
        return Math.max(0, st.n - if (recorder.enabled) recorder.written(1) else 0)
    }

    /** Why clearing now would lose data, null: it would not. */
    @Synchronized
    fun clearLoses(): String? {
        if (saveRest() == 0) return null
        val (n, k) = recorder.missing()
        val what = listOf(if (n > 0) "${grouped(n)} sample${plural(n)}" else "", if (k > 0) "$k event${plural(k)}" else "").filter { it.isNotEmpty() }
        return "${what.joinToString(" and ")} not in a file yet. Auto-save failed: ${recorder.error}"
    }

    @Synchronized
    fun open(files: List<Source>) {
        if (connected) return toast("Disconnect first: opening a recording replaces the data shown.")
        if (busy.isNotEmpty()) return toast("Still busy: $busy")
        if (files.isEmpty()) return
        busy = "Opening ${files.size} file${plural(files.size)} …"
        changed()
        Thread({
            val rec = try {
                readRecords(files, arena) { busy = it }
            } catch (e: Throwable) {
                synchronized(this) {
                    busy = ""
                    status = "Opening failed: ${e.message ?: e.javaClass.simpleName}"
                    toast(status)
                    changed()
                }
                return@Thread
            }
            synchronized(this) {
                busy = ""
                try {
                    showRecord(rec)
                } catch (e: Throwable) {
                    status = "Opening failed: ${e.message ?: e.javaClass.simpleName}"
                }
                changed()
            }
        }, "open").start()
    }

    private fun showRecord(rec: Record) {
        if (rec.store.n == 0) {
            rec.store.clear()
            rec.store2.clear()
            status = "No sensor 1 data in these files."
            toast(status)
            return
        }
        clearData()
        stores = arrayOf(rec.store, rec.store2)
        val (low, high) = filters()
        for (s in stores) s.setFilters(low, high)
        val two = st2.n > 0
        info = rec.info1
        info2 = if (two) rec.info2 else mapOf("sensor" to "off")
        boards = LinkedHashMap()
        for ((id, name) in rec.boards) boards[id] = if (name.isEmpty()) boardNames().str(id, "") else name
        board = Pair("", "")  // none connected
        recorder.board = board
        time = TimeBase(0.0, rec.midnight)
        resetStream()
        for ((i, s) in stores.withIndex()) {  // check the whole record
            dropouts[i].reset()
            dropouts[i].update(s)
            lost[i + 1] = dropouts[i].lost
        }
        recorder.reset(st.n, st2.n)  // on disk already
        diffDone = 0
        updateDiff()
        published[0] = diffDone
        detector.reset()  // works through the record in steps (pulses appear over a few seconds)
        for (e in rec.events) addEvent(e, false)
        sensorText = "Recording: " + rec.files.take(3).joinToString(", ") + if (rec.files.size > 3) " …" else ""
        val span = st.last(C_T) - st.get(C_T, 0)
        val dur = if (span < 120) "${fix(span, 0)} s" else if (span < 7200) "${fix(span / 60, 0)} min" else "${fix(span / 3600, 1)} h"
        val where = BoardNames.label(boards.values)
        status = "Showing ${grouped(st.n)} samples ($dur) from ${rec.files.size} file${plural(rec.files.size)}" +
            if (where.isEmpty()) "" else " · $where"
        dataRevision++
    }

    // ---- analysis ----

    /** Column and store of a channel name, e.g. "p", "T2", "p_lp". */
    fun resolve(key: String): Pair<DataStore, Int>? {
        COLUMN_NAMES[key]?.let { return Pair(st, it) }
        if (key.endsWith("2")) COLUMN_NAMES[key.substring(0, key.length - 1)]?.let { if (it != C_DP12 && it != C_PAVG) return Pair(st2, it) }
        return null
    }

    /** Where the values of a channel end: dp12 and pavg are filled in behind the newest samples. */
    fun endOf(s: DataStore, col: Int): Int = if (col == C_DP12 || col == C_PAVG) diffDone else s.n

    /** Datasheet noise density (Pa/√Hz) of a pressure channel at the running settings, NaN if unknown. */
    fun datasheetDensity(key: String): Double {
        fun density(i: Map<String, String>): Double = try {
            if (i["ok"] != "1") Double.NaN
            else predict(lower(i["sensor"] ?: ""), toInt(i["osr_p"], 1), toInt(i["osr_t"], 1), toInt(i["iir"]), toDouble(i["rate"]), toInt(i["osr_h"])).density
        } catch (e: IllegalArgumentException) {
            Double.NaN
        }
        return when (key) {
            "p" -> density(info)
            "p2" -> density(info2)
            "dp12" -> Math.hypot(density(info), density(info2))
            "pavg" -> Math.hypot(density(info), density(info2)) / 2
            else -> Double.NaN
        }
    }

    @Synchronized
    fun analyse(key: String, seconds: Double) {
        if (analysing) return
        val (s, col) = resolve(key) ?: return
        val end = endOf(s, col)
        var a = Math.min(s.startOfLast(seconds), end)
        // two arrays of doubles have to fit into the heap
        val most = (Runtime.getRuntime().maxMemory() / 48).toInt()
        val cut = end - a > most
        if (cut) a = end - most
        fun answer(text: String) {
            analysisResult = obj("key" to key, "text" to text)
            analysisData = null
            analysisId++
        }
        if (end - a < 64) return answer("Not enough data yet.")
        val x = s.slice(col, a, end)
        if (x.none { isNum(it) }) return answer("$key has no values (e.g. no humidity from this sensor).")
        val step = Math.max(1, (end - a) / 20000)
        val some = DoubleArray((end - a) / step) { s.get(C_DT, a + it * step) }
        val limit = 1.5 * median(some)
        var sum = 0.0
        var c = 0
        for (i in a until end) {
            val d = s.get(C_DT, i)
            if (d <= limit) {
                sum += d
                c++
            }
        }
        val span = s.get(C_T, end - 1) - s.get(C_T, a)
        val ref = datasheetDensity(key)
        analysing = true
        Thread({
            val r = try {
                analyze(sum / Math.max(c, 1), span, x)
            } catch (e: Throwable) {
                null
            }
            synchronized(this) {
                analysing = false
                if (r == null) answer("The analysis failed: not enough memory for this range.")
                else if (r.asd.isEmpty()) answer("Not enough data yet.")
                else {
                    val pa = UNITS[key] == "Pa"
                    val unit = UNITS[key] ?: ""
                    val f = if (pa) 1e3 else 1.0
                    val u = if (pa) "mPa" else unit
                    var text = "${grouped(r.n)} samples over ${fix(r.span, 1)} s at ${fix(r.fs, 1)} Sa/s · white-noise floor ${fmtG(r.floor * f, 3)} $u$PER_ROOT · " +
                        "σ ${fmtG(r.sigma, 3)} $unit · lowest Allan deviation ${fmtG(r.adevMin, 3)} $unit at τ = ${fmtG(r.tauMin, 3)} s"
                    if (isNum(ref)) text += " · datasheet ${fmtG(ref * f, 3)} $u$PER_ROOT (dashed)"
                    if (cut) text += " · newest part only: the whole range does not fit into the phone's memory"
                    analysisResult = obj("key" to key, "unit" to unit, "text" to text, "ref" to ref)
                    analysisData = r
                    analysisId++
                }
            }
        }, "analysis").start()
    }

    /** Waits until everything recorded so far is in the files. */
    fun flush(seconds: Long): Boolean {
        synchronized(this) { record(true) }
        return recorder.drain(seconds * 1000)
    }

    companion object {
        private const val PER_ROOT = "/\u2060√\u2060Hz"  // kept on one line
        const val DIFF_MAX_GAP_S = 0.1  // no p - p2 where sensor 2 has a gap longer than this
        val COLUMN_NAMES: Map<String, Int> = linkedMapOf("t" to C_T, "p" to C_P, "T" to C_TEMP, "RH" to C_RH, "dt" to C_DT, "seq" to C_SEQ,
            "p_lp" to C_LP, "p_hp" to C_HP, "dp12" to C_DP12, "pavg" to C_PAVG)
        val UNITS: Map<String, String> = linkedMapOf("t" to "s", "p" to "Pa", "T" to "°C", "RH" to "%", "dt" to "ms", "p_lp" to "Pa", "p_hp" to "Pa",
            "dp12" to "Pa", "pavg" to "Pa").also { m -> for (k in listOf("t", "p", "T", "RH", "dt", "p_lp", "p_hp")) m[k + "2"] = m[k]!! }
        val KEYS1 = listOf("t", "p", "T", "RH", "dt", "seq", "p_lp", "p_hp")
        val KEYS2 = KEYS1 + KEYS1.map { it + "2" } + listOf("dp12", "pavg")
    }
}

/** Settings as one JSON file, written completely or not at all. */
class Prefs(private val file: File) {
    private val values = LinkedHashMap(Json.obj(readText(file)))

    @Synchronized
    fun put(key: String, v: Any?) {
        values[key] = v
        try {
            file.parentFile?.mkdirs()
            val tmp = File(file.path + ".tmp")
            tmp.writeBytes(Json.write(values).toByteArray(Charsets.UTF_8))
            tmp.renameTo(file)
        } catch (e: java.io.IOException) {
        }
    }

    @Synchronized
    fun get(key: String): Any? = values[key]

    @Synchronized
    fun map(key: String): Map<String, Any?> = values.map(key)
    fun num(key: String, d: Double) = (get(key) as? Number)?.toDouble() ?: d
    fun str(key: String, d: String) = (get(key) as? String) ?: d
    fun bool(key: String, d: Boolean) = (get(key) as? Boolean) ?: d
}
