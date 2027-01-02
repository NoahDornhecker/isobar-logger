package isobarlogger.core

import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder

class Reply(val mime: String, val bytes: ByteArray)

/** Things only the app around the engine can do. */
interface Host {
    /** Opens the system's file picker; the files chosen are opened by the engine. */
    fun pickFiles()
    fun share(files: List<File>)
    fun themeChanged(dark: Boolean)
    fun keepScreenOn(on: Boolean)
    val canShare: Boolean
}

/**
 * What the user interface (assets/www) asks for: /api/frame several times a second (live values and what the plots draw),
 * /api/config when frame reports a new revision, /api/events, /api/analysis, and /api/cmd for everything the user does.
 */
class Api(private val e: Engine, private val platform: Platform, private val host: Host) {
    fun handle(path: String, q: Map<String, String>): Reply? {
        val args = Json.obj(q["q"])
        return when (path) {
            "/api/frame" -> frame(args)
            "/api/config" -> json(config())
            "/api/events" -> json(events())
            "/api/analysis" -> analysis()
            "/api/cmd" -> json(try {
                command(q["c"] ?: "", args)
            } catch (x: Exception) {
                e.toast("Failed: ${x.message ?: x.javaClass.simpleName}")
                obj("ok" to false)
            })
            else -> null
        }
    }

    private fun json(v: Any?) = Reply("application/json", Json.write(v).toByteArray(Charsets.UTF_8))

    /** Length of the JSON part (int32), JSON, padding to 8 bytes, then the arrays as float64, all little endian. */
    private fun binary(head: Any?, data: Doubles): Reply {
        val j = Json.write(head).toByteArray(Charsets.UTF_8)
        val start = (4 + j.size + 7) / 8 * 8
        val b = ByteBuffer.allocate(start + 8 * data.n).order(ByteOrder.LITTLE_ENDIAN)
        b.putInt(j.size)
        b.put(j)
        b.position(start)
        b.asDoubleBuffer().put(data.a, 0, data.n)
        return Reply("application/octet-stream", b.array())
    }

    private fun put(data: Doubles, x: DoubleArray): Int {
        val at = data.n
        if (at + x.size > data.a.size) data.a = data.a.copyOf(Math.max(2 * data.a.size, at + x.size))
        System.arraycopy(x, 0, data.a, at, x.size)
        data.n += x.size
        return at
    }

    // ---- frame ----

    private fun frame(q: Map<String, Any?>): Reply {
        val data = Doubles(8192)
        val head = synchronized(e) {
            val (gaps, more) = e.gaps()
            val rec = e.recorder.status()
            val path = e.recorder.path(1) ?: e.recorder.path(2)
            val h = obj(
                "rev" to e.revision, "erev" to e.eventRevision, "drev" to e.dataRevision, "aid" to e.analysisId,
                "connected" to e.connected, "busy" to e.busy, "status" to e.status, "sensor" to e.sensorText,
                "live" to e.liveValues(), "s2" to e.running2, "two" to e.hasSensor2, "hum" to e.humidity,
                "count" to "${grouped(e.st.n)} samples" + if (e.st2.n > 0) " + ${grouped(e.st2.n)} (sensor 2)" else "",
                "gaps" to gaps, "gapsMore" to more, "alarm" to e.alarmBanner,
                "rec" to if (!e.recorder.enabled) "Auto-save off" else if (!rec.second) "Auto-save failed" else if (path == null) "Auto-save on" else "Saving to ${path.name}",
                "recOk" to rec.second, "recText" to rec.first, "leco" to e.leco.status.first, "lecoOk" to e.leco.status.second,
                "midnight" to e.time.midnight, "n" to e.st.n,
                "toasts" to e.toastsAfter(q.num("toast", 0.0).toLong()).map { listOf(it.first, it.second) }
            )
            @Suppress("UNCHECKED_CAST")
            h["plots"] = q.list("plots").map { plot(it as Map<String, Any?>, data) }
            h
        }
        return binary(head, data)
    }

    private val evaluated = HashMap<String, Pair<Double, Any?>>()

    /** The curves of one plot. x: channel or "index"; cut: only the last seconds; range: visible x range, null: everything. */
    private fun plot(q: Map<String, Any?>, data: Doubles): Any? {
        val xKey = q.str("x", "t")
        val byTime = xKey == "t" || xKey == "t2"
        val byIndex = xKey == "index"
        val cut = q.num("cut", 0.0)
        val width = q.int("width", 400)
        val range = q.list("range").map { (it as Number).toDouble() }
        val main = q.str("y", "")
        val out = obj("id" to q["id"])
        val curves = ArrayList<Any?>()
        for (k in q.list("ys")) {
            val key = k as String
            val (s, col) = e.resolve(key) ?: continue
            val end = e.endOf(s, col)
            val w0 = Math.min(if (cut > 0 && e.st.n > 0) s.indexAt(e.st.last(C_T) - cut) else 0, end)
            val c = obj("k" to key, "last" to if (s.n > 0 && end > 0) s.get(col, end - 1) else null)
            if (byTime || byIndex) {
                var a = w0
                var b = end
                if (range.size == 2) {
                    if (byIndex) {
                        a = Math.max(a, w0 + clip(Math.floor(range[0]) - 1))
                        b = Math.min(b, w0 + clip(Math.ceil(range[1]) + 2))
                    } else {
                        a = Math.max(a, s.indexAt(range[0]) - 1)
                        b = Math.min(b, s.indexAt(range[1]) + 1)
                    }
                }
                val (idx, y) = s.envelope(col, a, b, width)
                val x = DoubleArray(idx.size) { if (byIndex) idx[it] - w0 else s.get(C_T, idx[it].toInt()) }
                c["at"] = put(data, x)
                put(data, y)
                c["n"] = x.size
            } else {
                // one channel over another: every sample, thinned out evenly above MAX_XY
                val xs = e.resolve(xKey) ?: continue
                val step = Math.max(1, (end - w0 + MAX_XY - 1) / MAX_XY)
                val n = Math.max(0, (end - w0) / step)
                val y = DoubleArray(n) { s.get(col, w0 + it * step) }
                val x = DoubleArray(n) { i ->
                    val at = w0 + i * step
                    if (xs.first === s) xs.first.get(xs.second, at) else valueAt(xs.first, xs.second, s.get(C_T, at))
                }
                c["at"] = put(data, x)
                put(data, y)
                c["n"] = n
            }
            if (q.bool("mm", false)) {
                val (lo, hi) = s.limits(col)
                c["mm"] = listOf(lo, hi)
            }
            curves.add(c)
        }
        out["curves"] = curves
        if (q.bool("ev", false)) out["ev"] = evaluate(q, main, xKey, cut)
        return out
    }

    private fun clip(x: Double): Int = Math.max(-1e9, Math.min(1e9, x)).toInt()

    /** A channel of the other sensor, interpolated to time t. */
    private fun valueAt(s: DataStore, col: Int, t: Double): Double {
        if (s.n < 2) return Double.NaN
        val i = s.indexAt(t)
        if (i == 0) return if (s.get(C_T, 0) == t) s.get(col, 0) else Double.NaN
        if (i >= s.n) return Double.NaN
        val t0 = s.get(C_T, i - 1)
        val t1 = s.get(C_T, i)
        val y0 = s.get(col, i - 1)
        return y0 + (s.get(col, i) - y0) * (t - t0) / (t1 - t0)
    }

    /** Mean and standard deviation between the two vertical lines, or of what the plot shows. A few times a second. */
    private fun evaluate(q: Map<String, Any?>, key: String, xKey: String, cut: Double): Any? {
        val id = "${q["id"]}|$key|$xKey|$cut|${q["vls"]}|${e.dataRevision}"
        evaluated[id]?.let { if (monoS() - it.first < 0.3) return it.second }
        val (s, col) = e.resolve(key) ?: return null
        val end = e.endOf(s, col)
        val w0 = Math.min(if (cut > 0 && e.st.n > 0) s.indexAt(e.st.last(C_T) - cut) else 0, end)
        val v = q.list("vls").map { (it as Number).toDouble() }.sorted()
        var a = w0
        var b = end
        var r: Pair<Double, Double>? = null
        if (v.size == 2) {
            if (xKey == "t" || xKey == "t2") {
                a = s.indexAt(v[0])
                b = Math.min(s.indexAt(Math.nextUp(v[1])), end)
            } else if (xKey == "index") {
                a = w0 + Math.max(clip(Math.floor(v[0])), 0)
                b = Math.min(w0 + clip(Math.ceil(v[1])) + 1, end)
            } else {
                val xs = e.resolve(xKey) ?: return null
                val sel = Doubles()
                for (i in 0 until end) {
                    val x = if (xs.first === s) xs.first.get(xs.second, i) else valueAt(xs.first, xs.second, s.get(C_T, i))
                    if (x >= v[0] && x <= v[1]) s.get(col, i).let { y -> if (isNum(y)) sel.add(y) }
                }
                val m = meanOf(sel.array())
                var q2 = 0.0
                for (i in 0 until sel.n) q2 += (sel.a[i] - m) * (sel.a[i] - m)
                r = Pair(m, Math.sqrt(q2 / Math.max(sel.n, 1)))
            }
        }
        val (mean, std) = r ?: s.meanStd(col, a, Math.max(a, b))
        val text = if (mean.isNaN()) "no values" else "${fmtG(mean, 8)} ± ${fmtG(std, 4)}"
        if (evaluated.size > 50) evaluated.clear()
        evaluated[id] = Pair(monoS(), text)
        return text
    }

    // ---- lists ----

    private fun events(): Any? = synchronized(e) {
        val most = 500
        val list = e.events
        obj("rev" to e.eventRevision, "pulses" to list.count { it.kind == "pulse" }, "all" to list.size,
            "events" to list.subList(Math.max(0, list.size - most), list.size).map {
                obj("id" to it.id, "kind" to it.kind, "t" to it.t, "clock" to clockText(e.time.midnight, it.t), "cls" to it.cls, "peak" to it.peak,
                    "fwhm" to it.fwhmMs, "rise" to it.riseMs, "dur" to it.durS, "peak2" to it.peak2, "delay" to it.delayMs, "text" to it.text)
            })
    }

    private fun analysis(): Reply = synchronized(e) {
        val data = Doubles()
        val h = obj("id" to e.analysisId)
        e.analysisResult?.let { h.putAll(it) }
        e.analysisData?.let {
            h["f"] = listOf(put(data, it.f), it.f.size)
            h["asd"] = put(data, it.asd)
            h["tau"] = listOf(put(data, it.tau), it.tau.size)
            h["adev"] = put(data, it.adev)
        }
        binary(h, data)
    }

    private fun config(): Any? {
        val usb = platform.usbPorts()
        return synchronized(e) {
            val names = e.boardNames()
            val ports = ArrayList<Any?>()
            for (p in usb) {
                val n = names.str(p.boardId, "")
                ports.add(obj("id" to p.id, "title" to if (n.isEmpty()) p.name else n, "more" to if (n.isEmpty()) "On USB" else "${p.name} on USB", "kind" to "usb"))
            }
            for ((id, b) in e.knownWifi()) {
                val address = b.str("address", "")
                val n = names.str(id, "")
                val type = boardName(b.str("board", "")).let { if (it.isEmpty()) "Board" else it }
                ports.add(obj("id" to address, "title" to if (n.isEmpty()) address else n,
                    "more" to "$type on WiFi" + (if (n.isEmpty()) "" else ", $address") + if (e.answered(address)) "" else ", not found right now", "kind" to "wifi"))
            }
            ports.add(obj("id" to SIM_PORT, "title" to "Simulator", "more" to "Two emulated BMP581, to try the app without hardware", "kind" to "sim"))
            val (low, high) = e.filters()
            val w = e.wifi
            val b = e.info["board"]
            val connectedBoard = e.connected && e.board.first.isNotEmpty()
            obj(
                "rev" to e.revision, "port" to e.port, "ports" to ports, "searching" to e.searchingBoards,
                "settings" to e.settings, "clearOnApply" to e.clearOnApply, "detected" to e.detected,
                "specs" to SPECS.mapValues { obj("name" to it.value.name, "osr" to it.value.osr, "iir" to it.value.iir, "addrs" to it.value.addrs, "osrH" to it.value.osrH) },
                "csMax" to (BOARDS[b ?: ""]?.second ?: 54), "csHint" to csHint(b),
                "keys" to if (e.hasSensor2) Engine.KEYS2 else Engine.KEYS1, "units" to Engine.UNITS,
                "found" to e.found, "scanned" to e.scanned,
                "applied" to applied(e.info), "applied2" to if (e.info2["sensor"] == "off") "Off" else applied(e.info2),
                "s2show" to (e.running2 || e.found.size >= 2 || e.st2.n > 0), "offset" to e.p2Offset,
                "board" to obj(
                    "name" to if (connectedBoard) e.board.second else BoardNames.label(e.dataBoards.values),
                    "id" to if (connectedBoard) e.board.first else e.dataBoards.keys.joinToString(", "),
                    "editable" to connectedBoard
                ),
                "wifi" to if (b in WIFI_BOARDS && e.connected) obj("link" to w.link, "text" to w.text, "ok" to w.ok, "address" to w.address, "ssid" to w.ssid,
                    "saved" to w.saved, "sleep" to w.sleep, "searching" to w.searching, "joined" to w.joined, "networks" to w.networks) else null,
                "filters" to obj("lp_s" to low, "hp_s" to high),
                "recording" to e.recorder.cfg, "folder" to platform.label(e.recorder.folder),
                "alarms" to e.alarmsCfg, "leco" to e.lecoCfg, "lecoVars" to e.lecoVariables(),
                "detect" to e.detect, "threshold" to e.threshold,
                "plots" to e.ui("plots"), "theme" to e.ui("theme"), "screen" to (e.ui("screen") == true), "canShare" to host.canShare
            )
        }
    }

    private fun applied(i: Map<String, String>): String {
        if (i["ok"] != "1") return if (i.isEmpty()) "–" else "No sensor answering"
        val rate = toDouble(i["rate"])
        return "${sensorWhere(i)}\n${i["mode"] ?: ""}, OSR ${osrText(i)}, IIR ${i["iir"]}, " + if (rate <= 0) "max rate" else "${fmtG(rate)} Hz"
    }

    private fun prediction(s: Map<String, Any?>): Any? {
        val sensor = s.str("sensor", "auto").let { if (it == "auto") e.detected else it }
        val rate = s.num("rate", 0.0)
        val p = predict(sensor, s.int("osr_p", 1), s.int("osr_t", 1), s.int("iir", 0), rate, s.int("osr_h", 0))
        val notes = ArrayList<String>()
        if (rate > 0 && rate > p.maxRate) notes.add("${fmtG(rate)} Hz is above the ${fix(p.maxRate, 1)} Hz this oversampling allows.")
        if (sensor != "bmp581" && rate <= 0) notes.add("The ${SPECS[sensor]!!.name} runs slightly below 1/t_conv because of bus overhead.")
        if (p.noiseIsEstimate) notes.add("≈ σ with the IIR filter is estimated from a first-order filter model.")
        return obj("conv" to "${fix(p.convMs, 2)} ms", "rate" to "${fix(p.rate, 1)} Sa/s",
            "sigma" to (if (p.noiseIsEstimate) "≈" else "") + "${fix(p.noisePa, 2)} Pa", "dens" to "${fix(p.density * 1e3, 0)} mPa/√Hz",
            "f3db" to if (p.f3db.isNaN()) "Off" else "${fmtG(p.f3db, 3)} Hz", "note" to notes.joinToString(" "))
    }

    /** The recordings in the app's folder, newest first. */
    private fun recordings(): Any? {
        val folder = e.recorder.folder
        val files = folder.listFiles()?.filter { it.isFile } ?: emptyList()
        val byName = files.associateBy { it.name }
        val now = listOf(e.recorder.path(1)?.name, e.recorder.path(2)?.name)
        val list = files.filter { f ->
            val stem = stripExt(f.name)
            stem != f.name && !stem.endsWith("_events") && !stem.endsWith("_sensor2")
        }.sortedByDescending { it.lastModified() }
        return obj("folder" to platform.label(folder), "files" to list.map { f ->
            val stem = stripExt(f.name)
            val s2 = byName["${stem}_sensor2.csv"] ?: byName["${stem}_sensor2.csv.gz"]
            val ev = byName["${stem}_events.csv"]
            obj("name" to f.name, "size" to f.length() + (s2?.length() ?: 0), "time" to f.lastModified(), "s2" to (s2 != null), "events" to (ev != null), "now" to (f.name in now))
        })
    }

    private fun filesOf(names: List<Any?>): List<File> {
        val folder = e.recorder.folder
        return names.map { File(folder, File(it.toString()).name) }.filter { it.exists() }
    }

    private fun withCompanions(files: List<File>): List<File> = files.flatMap { f ->
        val stem = stripExt(f.name)
        listOf(f) + listOf("_sensor2.csv", "_sensor2.csv.gz", "_events.csv").map { File(f.parentFile, stem + it) }.filter { it.exists() }
    }

    // ---- what the user does ----

    private fun background(job: () -> Unit) = Thread(job, "command").start()

    private fun command(c: String, a: Map<String, Any?>): Any? {
        when (c) {
            "connect" -> background { e.connect(a.str("port", e.port)) }
            "disconnect" -> background { e.disconnect() }
            "search" -> e.searchBoards()
            "apply" -> e.applySettings(a.map("settings"), a.bool("clear", true))
            "scan" -> e.scanBus()
            "zero" -> e.zeroOffset(a.bool("on", true))
            "nameBoard" -> e.nameBoard(a.str("name", ""))
            "filters" -> e.setFilters(Math.max(0.0, a.num("lp_s", 0.1)), Math.max(0.1, a.num("hp_s", 10.0)))
            "recording" -> e.setRecording(a)
            "alarms" -> e.setAlarms(a)
            "leco" -> e.setLeco(a)
            "eventsCfg" -> e.setEvents(a.bool("detect", true), a.num("threshold", 5.0))
            "clearEvents" -> e.clearEvents()
            "noteTime" -> return e.noteTime().let { t -> obj("t" to t, "clock" to clockText(e.time.midnight, t)) }
            "addNote" -> e.addNote(a.num("t", Double.NaN), a.str("text", ""))
            "clear" -> {
                val loses = if (a.bool("force", false)) null else e.clearLoses()
                if (loses != null) return obj("ask" to loses)
                e.clearData()
            }
            "saveName" -> return synchronized(e) { obj("name" to e.saveName(), "n" to e.st.n) }
            "save" -> e.save(a.str("name", "")) { files -> if (a.bool("share", false) && files.isNotEmpty()) host.share(files) }
            "recordings" -> return recordings()
            "open" -> {
                val n = e.unsaved()
                if (n > 0 && !a.bool("force", false)) return obj("ask" to "${grouped(n)} samples in the app are not saved. Discard them?")
                e.open(filesOf(a.list("files")).map { DiskSource(it) })
            }
            "pick" -> {
                val n = e.unsaved()
                if (n > 0 && !a.bool("force", false)) return obj("ask" to "${grouped(n)} samples in the app are not saved. Discard them?")
                host.pickFiles()
            }
            "share" -> background {
                e.flush(5)
                host.share(withCompanions(filesOf(a.list("files"))))
            }
            "predict" -> return prediction(a)
            "analyse" -> e.analyse(a.str("key", "p"), a.num("range", 60.0))
            "wifiFind" -> synchronized(e) { e.send(e.wifi.find()) }
            "wifiJoin" -> synchronized(e) { e.wifi.join(a.str("ssid", ""), a.str("password", ""))?.let { e.send(it) } }
            "wifiForget" -> e.send("wifi forget")
            "wifiSleep" -> e.send("wifi sleep " + if (a.bool("on", false)) "on" else "off")
            "wifiUse" -> background { e.switchToWifi() }
            "ui" -> {
                e.putUi(a.str("key", ""), a["value"])
                if (a.str("key", "") == "theme") host.themeChanged(a["value"] != "light")
                if (a.str("key", "") == "screen") host.keepScreenOn(a["value"] == true)
            }
            else -> throw IllegalArgumentException("unknown command $c")
        }
        return obj("ok" to true)
    }

    companion object {
        private const val MAX_XY = 20000
    }
}
