package isobarlogger.core

import java.io.IOException
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.Socket
import java.net.SocketTimeoutException
import java.util.Arrays
import java.util.Random
import java.util.concurrent.ConcurrentLinkedQueue
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

// Where the samples come from: a board on USB, a board on WiFi, or the simulator (port of the readers in
// gui/isobar_logger.py). Each runs in its own thread and calls the listener from it.

const val ROW = 5  // numbers per sample: seq, t_us, p_raw, T_raw, H_raw (-1: none)

interface ReaderListener {
    fun onBatch(r: Reader, ch: Int, rows: LongArray, m: Int)
    fun onMessage(r: Reader, line: String)  // '#...' lines
    fun onLinked(r: Reader, up: Boolean, address: String)  // WiFi: connected again / connection lost
    fun onSignal(r: Reader, rssi: Int)
    /** The reader has ended by itself (error text) or was stopped (null). */
    fun onEnded(r: Reader, error: String?)
}

abstract class Reader(protected val listener: ReaderListener, name: String) : Thread(name) {
    @Volatile
    protected var stopped = false

    abstract fun send(cmd: String)
    open fun requestStop() {
        stopped = true
    }
}

/** Turns the board's text lines into batches and messages. */
abstract class LineReader(listener: ReaderListener, name: String) : Reader(listener, name) {
    private var line = ByteArray(4096)
    private var len = 0
    private val rows = arrayOf(LongArray(0), LongArray(64 * ROW), LongArray(64 * ROW))
    private val count = IntArray(3)
    private var lastEmit = System.nanoTime()
    protected val skip = longArrayOf(-1, -1, -1)  // sensor -> last number received; repeated lines up to it are dropped
    protected val newest = longArrayOf(-1, -1, -1)

    @Synchronized
    protected fun flushRows() {
        for (ch in 1..2) if (count[ch] > 0) {
            val m = count[ch]
            newest[ch] = rows[ch][(m - 1) * ROW]
            count[ch] = 0
            listener.onBatch(this, ch, rows[ch], m)
        }
        lastEmit = System.nanoTime()
    }

    protected open fun control(line: String) = listener.onMessage(this, line)

    @Synchronized
    protected fun resetLine() {
        len = 0
    }

    @Synchronized
    protected fun feed(b: ByteArray, n: Int) {
        for (i in 0 until n) {
            val c = b[i]
            if (c == 10.toByte()) {
                parse()
                len = 0
            } else {
                if (len == line.size) {
                    if (len > 1 shl 16) len = 0 else line = Arrays.copyOf(line, 2 * len)
                }
                line[len++] = c
            }
        }
    }

    private fun parse() {
        var a = 0
        var e = len
        while (a < e && line[a] <= 32) a++
        while (e > a && line[e - 1] <= 32) e--
        if (a == e) return
        if (line[a] == 35.toByte()) {
            flushRows()  // keep the order: data before the message stays before it
            control(String(line, a, e - a, Charsets.UTF_8))
            return
        }
        var ch = 1
        if (e - a > 2 && line[a] == 50.toByte() && line[a + 1] == 58.toByte()) {  // "2:" second sensor
            ch = 2
            a += 2
        }
        val at = count[ch] * ROW
        if (at + ROW > rows[ch].size) rows[ch] = Arrays.copyOf(rows[ch], 2 * rows[ch].size)
        val r = rows[ch]
        var k = 0
        while (true) {
            var neg = false
            if (a < e && line[a] == 45.toByte()) {
                neg = true
                a++
            }
            var v = 0L
            val s = a
            while (a < e && line[a] in 48..57) v = v * 10 + (line[a++] - 48)
            if (a == s || a - s > 12 || k >= ROW) return  // not a number
            r[at + k++] = if (neg) -v else v
            if (a == e) break
            if (line[a++] != 44.toByte()) return
        }
        if (k == ROW - 1) r[at + ROW - 1] = -1 else if (k != ROW) return  // H_raw only from a BME280 with humidity on
        if (skip[ch] >= 0) {
            if (r[at] <= skip[ch]) return
            skip[ch] = -1
        }
        count[ch]++
    }

    @Synchronized
    protected fun emitDue() {
        if (count[1] + count[2] > 0 && System.nanoTime() - lastEmit > EMIT_NS) flushRows()
    }

    companion object {
        private const val EMIT_NS = 20_000_000L
    }
}

/** A serial connection. Reading and writing happen in different threads. */
interface SerialLink {
    /** Opens the port with DTR on and RTS off: RTS without DTR would reset a XIAO, and the boards wait for DTR. */
    fun open()
    /** Blocks until there is data. Returns the number of bytes, or -1 once the link is closed or lost. */
    fun read(b: ByteArray): Int
    fun write(b: ByteArray)
    /** Ends a waiting read(). May be called more than once. */
    fun close()
}

class SerialReader(private val portName: String, private val link: SerialLink, init: List<String>, listener: ReaderListener) :
    LineReader(listener, "usb") {
    private val cmds = LinkedBlockingQueue<String>(init)
    @Volatile
    private var listening = false
    @Volatile
    private var error: String? = null

    override fun send(cmd: String) {
        cmds.put(cmd)
    }

    override fun requestStop() {
        super.requestStop()
        cmds.offer("")  // wakes the writer, which says goodbye and closes the link
    }

    override fun run() {
        try {
            link.open()
        } catch (e: Exception) {
            link.close()
            listener.onEnded(this, "Cannot open $portName: ${e.message}")
            return
        }
        val writer = Thread({ writeLoop() }, "usb-write")
        writer.start()
        val b = ByteArray(16384)
        try {
            while (true) {
                val n = link.read(b)
                if (n < 0) break
                if (!listening) continue  // left over from before
                feed(b, n)
                emitDue()
            }
            if (!stopped && error == null) error = "the board was unplugged or reset"
        } catch (e: Exception) {
            if (!stopped && error == null) error = e.message ?: "connection lost"
        }
        listening = false
        cmds.offer("")
        link.close()
        writer.join(2000)
        flushRows()
        listener.onEnded(this, if (stopped) null else "USB connection lost: $error")
    }

    private fun writeLoop() {
        try {
            link.write("x\n".toByteArray())
            sleep(100)
            resetLine()
            listening = true
            while (!stopped && listening) {
                val c = cmds.poll(20, TimeUnit.MILLISECONDS)
                if (c != null && c.isNotEmpty()) link.write((c + "\n").toByteArray())
                emitDue()
            }
            if (stopped) link.write("x\n".toByteArray())
        } catch (e: Exception) {
            if (!stopped && error == null) error = e.message ?: "writing failed"
        }
        link.close()
    }
}

/**
 * A board on the network (firmware/src/net.h).
 *
 * The first connection has to work within FIRST_S. After that a lost connection is set up again until the app disconnects.
 * The board keeps the samples of about the last 7 s, so short interruptions leave no hole: "resume" continues where the
 * data stopped.
 */
class WifiReader(
    @Volatile var address: String,
    @Volatile var config: List<String>,  // sent when the board starts a new run by itself (it was switched off)
    private val firstCommands: List<String>,
    private var boardId: String,  // expected; from the first connection on it must stay the same
    listener: ReaderListener,
    private val binder: SocketBinder,
    private val discover: () -> List<FoundBoard>
) : LineReader(listener, "wifi") {
    private val cmds = ConcurrentLinkedQueue<String>()
    private var ended: String? = null  // the board said goodbye
    private var resumed: Boolean? = null
    private var connectedBefore = false
    private val buf = ByteArray(65536)

    override fun send(cmd: String) {
        cmds.add(cmd)
    }

    override fun control(line: String) {
        when {
            line.startsWith("#LINK") -> parseKv(line)["rssi"]?.let { listener.onSignal(this, toInt(it)) }
            line.startsWith("#BYE") -> ended = line.substring(4).trim()
            line.startsWith("#RESUME") -> resumed = line.trim().endsWith("1")
            else -> super.control(line)
        }
    }

    /** Connects and reads the greeting. */
    private fun connect(): Socket {
        val (host, port) = splitAddress(address)
        val s = Socket()
        try {
            val ip = InetAddress.getByName(host)
            binder.bind(s, ip)
            s.connect(InetSocketAddress(ip, port), if (connectedBefore) 700 else 2000)
            s.tcpNoDelay = true
            s.soTimeout = 2000
            val sb = StringBuilder()
            val input = s.getInputStream()
            while (true) {  // byte by byte: samples may follow directly
                val c = try {
                    input.read()
                } catch (e: SocketTimeoutException) {
                    -1
                }
                if (c < 0 || sb.length > 200) throw IOException("no Isobar Logger answers there")
                if (c == 10) break
                sb.append(c.toChar())
            }
            val hello = sb.toString().trim()
            if (!hello.startsWith("#HELLO isobar")) throw IOException("no Isobar Logger answers there")
            val id = parseKv(hello)["id"] ?: ""
            if (connectedBefore && id != boardId) throw IOException("another board has this address now")
            boardId = id
            listener.onMessage(this, hello)
            s.soTimeout = 10
            return s
        } catch (e: Throwable) {
            s.close()
            throw e
        }
    }

    /** The board may have got another address. */
    private fun find() {
        if (boardId.isEmpty()) return
        for (b in discover()) if (b.id == boardId && b.address != address) {
            address = b.address
            return
        }
    }

    private fun pause(seconds: Double) {
        val end = monoS() + seconds
        while (!stopped && monoS() < end) sleep(20)
    }

    private fun Socket.say(cmd: String) = getOutputStream().write((cmd + "\n").toByteArray())

    override fun run() {
        val begin = monoS()
        var lostAt = 0.0
        var tries = 0
        while (!stopped) {
            val s = try {
                connect()
            } catch (e: Exception) {
                if (!connectedBefore && monoS() - begin > FIRST_S) {
                    listener.onEnded(this, "No connection to $address: ${e.message}")
                    return
                }
                if (++tries % 5 == 1) find()  // takes a moment; every second counts while the board's buffer fills
                pause(0.1)
                continue
            }
            try {
                if (!connectedBefore) {
                    connectedBefore = true
                    for (c in firstCommands) s.say(c)
                } else {
                    resume(s, monoS() - lostAt)
                }
                stream(s)
            } catch (e: IOException) {
                // connection lost: set up again below
            } finally {
                flushRows()
                finish(s)
            }
            ended?.let {
                listener.onEnded(this, "Disconnected: $it")
                return
            }
            if (!stopped) {
                lostAt = monoS()
                listener.onLinked(this, false, address)
            }
        }
        listener.onEnded(this, null)
    }

    private fun resume(s: Socket, outage: Double) {
        resetLine()
        resumed = null
        if (outage < RESUME_S) {
            for (ch in 1..2) skip[ch] = newest[ch]
            s.say("resume")
            val end = monoS() + 3
            while (resumed == null && !stopped) {
                if (monoS() > end) throw IOException("the board does not answer")
                receive(s)
            }
        }
        if (resumed != true) {  // it was switched off, or the interruption was too long
            for (ch in 1..2) {
                skip[ch] = -1
                newest[ch] = -1
            }
            listener.onMessage(this, "#RESTART")
            for (c in config) s.say(c)
            s.say("s")
        }
        listener.onLinked(this, true, address)
    }

    /** False if nothing came within the timeout. */
    private fun receive(s: Socket): Boolean {
        val n = try {
            s.getInputStream().read(buf)
        } catch (e: SocketTimeoutException) {
            return false
        }
        if (n < 0) throw IOException("closed by the board")
        feed(buf, n)
        return true
    }

    private fun stream(s: Socket) {
        var heard = monoS()
        while (!stopped && ended == null) {
            while (true) s.say(cmds.poll() ?: break)
            if (receive(s)) heard = monoS()
            else if (monoS() - heard > SILENT_S) throw IOException("no sign of life from the board")
            emitDue()
        }
    }

    private fun finish(s: Socket) {
        try {
            if (stopped && ended == null) {
                s.say("x")
                s.shutdownOutput()
                s.soTimeout = 300
                val end = monoS() + 0.5
                while (monoS() < end && s.getInputStream().read(buf) > 0) {  // until the board has closed, too
                }
            }
        } catch (e: IOException) {
        }
        try {
            s.close()
        } catch (e: IOException) {
        }
    }

    companion object {
        private const val FIRST_S = 20.0  // a board just switched on or used over USB has to join the network first
        private const val SILENT_S = 4.0  // the board sends at least one line per second
        private const val RESUME_S = 1800.0  // longer interruptions start a new run (the board's clock wraps after 71 min)
    }
}

// ---- simulator ----

/** One emulated sensor. On the simulated bus: BMP581 at 0x47 and 0x46, BMP280 at 0x76, BME280 at 0x77. */
private class SimSensor(val ch: Int) {
    val cfg = linkedMapOf(
        "sensor" to (if (ch == 1) "auto" else "off"), "addr" to "auto",
        "osr_p" to "1", "osr_t" to "1", "osr_h" to "1", "iir" to "0", "rate" to "0"
    )
    var on = false
    var addr: String? = null
    var seq = 0L
    private var tLast = Double.NaN
    private var fs = 1.0
    private var sigma0 = 1.0
    private var pole = 0.0
    private var y = Double.NaN
    private var pLsb = 1.0
    private var tLsb = 1.0
    private var hLsb = 0.0
    // sensor 2 stands a bit farther from the doors: weaker, slightly later, own clock
    private val gain = if (ch == 1) 1.0 else 0.6
    private val delay = if (ch == 1) 0.0 else 0.012
    private val clock = if (ch == 1) 1.0 else 0.9995

    fun apply(otherAddr: String?): String {
        val tag = if (ch == 1) "" else "2"
        on = false
        addr = null
        fun off(name: String) = "#INFO$tag sensor=$name chip_id=0x00 bus=none mode=- osr_p=1 osr_t=1 osr_h=0 iir=0 rate=0 " +
            "conv_ms=0.00 p_lsb=1 T_lsb=1 H_lsb=0 ok=0 board=sim"
        if (cfg["sensor"] == "off") return off("off")
        val key = if (cfg["sensor"] == "auto") "bmp581" else cfg["sensor"]!!
        val present = when (key) { "bmp581" -> listOf("0x47", "0x46"); "bmp280" -> listOf("0x76"); else -> listOf("0x77") }
        val free = present.filter { it != otherAddr }
        val a = (if (cfg["addr"] == "auto") free.firstOrNull() else cfg["addr"]) ?: return off("none")
        if (a !in free) return off("none")
        val sp = SPECS[key]!!
        val osrP = snapDown(toInt(cfg["osr_p"], 1), sp.osr)
        val osrT = snapDown(toInt(cfg["osr_t"], 1), sp.osr)
        val iir = snapDown(toInt(cfg["iir"]), sp.iir)
        val osrH = if (sp.osrH.isEmpty()) 0 else snapDown(toInt(cfg["osr_h"]), sp.osrH)
        val rate = toDouble(cfg["rate"])
        val bmx = key != "bmp581"
        val conv = sp.convMs(osrP, osrT, osrH)
        val fmax = 1e3 / (conv + if (bmx) 0.15 else 0.0)  // I2C overhead between back-to-back forced conversions
        fs = (if (rate <= 0) fmax else Math.min(rate, fmax * 0.93)) * clock
        sigma0 = sp.noisePa(osrP, 0)
        pole = sp.iirPole(iir)
        y = Double.NaN
        pLsb = if (bmx) 1 / 256.0 else 1 / 64.0
        tLsb = if (bmx) 0.01 else 1 / 65536.0
        hLsb = if (key == "bme280" && osrH > 0) 1 / 1024.0 else 0.0
        on = true
        addr = a
        val mode = if (rate > 0) "forced-timed" else if (bmx) "forced-b2b" else "continuous"
        val chip = when (key) { "bmp581" -> "0x50"; "bmp280" -> "0x58"; else -> "0x60" }
        return "#INFO$tag sensor=${sp.name} chip_id=$chip bus=sim addr=$a mode=$mode osr_p=$osrP osr_t=$osrT osr_h=$osrH " +
            "iir=$iir rate=${fmtG(rate)} conv_ms=${fix(conv, 2)} p_lsb=${fmtG(pLsb, 10)} T_lsb=${fmtG(tLsb, 10)} " +
            "H_lsb=${fmtG(hLsb, 10)} ok=1 board=sim"
    }

    fun generate(tNow: Double, doors: List<DoubleArray>, rng: Random): LongArray? {
        if (tLast.isNaN() || !on) tLast = tNow
        val m = if (on) ((tNow - tLast) * fs).toInt() else 0
        if (m <= 0) return null
        val out = LongArray(m * ROW)
        for (i in 0 until m) {
            val t = tLast + (i + 1) / fs
            var p = 101325.0 + 0.3 * t / 60 + sigma0 * rng.nextGaussian() + if (ch == 2) 4.0 else 0.0  // they differ by a few Pa
            for (d in doors) {
                val tau = t - d[0] - delay
                if (tau > 0) p += gain * d[1] * (1 - Math.exp(-tau / 0.05)) * Math.exp(-tau / 0.6)
            }
            if (pole > 0) {  // the sensor's IIR filter
                y = if (y.isNaN()) p else pole * y + (1 - pole) * p
                p = y
            }
            val temp = 22.5 + 0.01 * Math.sin(t / 30) + 0.002 * rng.nextGaussian()
            val o = i * ROW
            out[o] = seq++
            out[o + 1] = (t * 1e6).toLong() and 0xFFFFFFFFL
            out[o + 2] = Math.round(p / pLsb)
            out[o + 3] = Math.round(temp / tLsb)
            out[o + 4] = if (hLsb > 0) Math.round((45.0 + 0.5 * Math.sin(t / 45) + 0.02 * rng.nextGaussian()) / hLsb) else -1
        }
        tLast += m / fs
        return out
    }
}

/**
 * Emulates the firmware with up to two sensors. Honours sensor, oversampling, IIR and rate: the rate follows from the
 * datasheet conversion times and the noise from the datasheet tables, plus slow drift and door events every 4-8 s that both
 * sensors see.
 */
class SimReader(init: List<String>, listener: ReaderListener) : Reader(listener, "simulator") {
    private val cmds = ConcurrentLinkedQueue<String>(init)
    private val sensors = arrayOf(SimSensor(1), SimSensor(2))
    private var streaming = false

    override fun send(cmd: String) {
        cmds.add(cmd)
    }

    private fun info(ch: Int) {
        val other = sensors[2 - ch]
        listener.onMessage(this, sensors[ch - 1].apply(if (other.on) other.addr else null))
    }

    private fun command(cmd: String) {
        when {
            cmd == "s" -> {
                streaming = true
                for (ch in 1..2) {
                    sensors[ch - 1].seq = 0
                    info(ch)
                }
            }
            cmd == "x" -> streaming = false
            cmd == "scan" -> listener.onMessage(this, "#FOUND sim bmp581@0x47 bmp581@0x46 bmp280@0x76 bme280@0x77")
            cmd.startsWith("set") -> {
                val ch = if (cmd.startsWith("set2")) 2 else 1
                for ((k, v) in parseKv(cmd)) sensors[ch - 1].cfg[k] = v
                info(ch)
            }
        }
    }

    override fun run() {
        val rng = Random()
        info(1)
        info(2)
        val t0 = monoS()
        var next = 3.0
        val doors = ArrayList<DoubleArray>()
        while (!stopped) {
            while (true) command(cmds.poll() ?: break)
            sleep(20)
            val t = monoS() - t0
            while (t > next) {
                doors.add(doubleArrayOf(next, (if (rng.nextBoolean()) 1 else -1) * (2 + 10 * rng.nextDouble())))
                if (doors.size > 3) doors.removeAt(0)
                next += 4 + 4 * rng.nextDouble()
            }
            for (ch in 1..2) {
                val rows = sensors[ch - 1].generate(t, doors, rng)
                if (rows != null && streaming) listener.onBatch(this, ch, rows, rows.size / ROW)
            }
        }
        listener.onEnded(this, null)
    }
}
