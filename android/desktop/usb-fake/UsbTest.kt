import android.hardware.usb.*
import isobarlogger.core.*
import isobarlogger.viewer.UsbLink
import java.util.concurrent.atomic.AtomicLong

private var bad = 0
private fun check(name: String, ok: Boolean, more: String = "") {
    if (!ok) bad++
    println("${if (ok) "ok  " else "FAIL"} $name $more")
}

private class Run(val sampleEvery: Double, vendorId: Int = 0x2E8A) : ReaderListener {
    val manager = UsbManager()
    val c = UsbDeviceConnection()
    val n = AtomicLong()
    @Volatile var expected = 0L
    @Volatile var wrong = 0
    @Volatile var ended: String? = "running"
    @Volatile var streaming = false
    @Volatile var plugged = true
    val lost = AtomicLong()
    // an extra interface in front and one behind, like the XIAO's JTAG
    val device = UsbDevice(UsbInterface(0, 2, UsbEndpoint(3, 128)), UsbInterface(1, 10, UsbEndpoint(2, 0), UsbEndpoint(2, 128)), UsbInterface(2, 255, UsbEndpoint(2, 0), UsbEndpoint(2, 128)))
    val reader: SerialReader
    init {
        device.vendor = vendorId
        manager.devices["/dev/bus/usb/001/002"] = device
        manager.next = c
        reader = SerialReader("USB", UsbLink(manager, "/dev/bus/usb/001/002"), listOf("set sensor=auto", "scan", "s"), this)
        reader.start()
        Thread { board() }.also { it.isDaemon = true }.start()
    }
    fun board() {
        c.send("99,1,2,3\n17,".toByteArray())  // left over from before
        var at = 0
        var seq = 0L
        var t = System.nanoTime()
        while (plugged) {
            val r = c.received.toString()
            var e = r.indexOf('\n', at)
            while (e >= 0) {
                val cmd = r.substring(at, e)
                at = e + 1
                if (cmd == "s") { streaming = true; seq = 0; t = System.nanoTime(); c.send("#INFO sensor=BMP581 ok=1\n".toByteArray()) }
                if (cmd == "x") streaming = false
                e = r.indexOf('\n', at)
            }
            if (streaming && System.nanoTime() > t) {
                t += (sampleEvery * 1e9).toLong()  // not from now on: on a slow computer the delays would add up
                val s = "${seq},${seq * 2000},6484800,1474560\n".toByteArray()
                val cut = (seq % s.size).toInt()  // packets do not respect the lines
                for (part in listOf(s.copyOfRange(0, cut), s.copyOfRange(cut, s.size))) if (part.isNotEmpty()) while (!c.send(part)) { lost.incrementAndGet(); Thread.sleep(1); if (!plugged || !streaming) break }
                seq++
            } else Thread.sleep(0, 200000)
        }
    }
    override fun onBatch(r: Reader, ch: Int, rows: LongArray, m: Int) {
        for (i in 0 until m) { if (rows[i * ROW] != expected || rows[i * ROW + 1] != expected * 2000) wrong++; expected = rows[i * ROW] + 1 }
        n.addAndGet(m.toLong())
    }
    override fun onMessage(r: Reader, line: String) {}
    override fun onLinked(r: Reader, up: Boolean, address: String) {}
    override fun onSignal(r: Reader, rssi: Int) {}
    override fun onEnded(r: Reader, error: String?) { ended = error }
}

/**
 * A XIAO with Arduino core 3.3.13: every time the host asks for data, its CPU is interrupted, also when there is none. While that
 * goes on, the program only gets a part of the CPU. The part is chosen so that uninterrupted polling gives the 335 Sa/s
 * measured on a Galaxy S24 Ultra; without it the board reaches the 493 Sa/s of the sensor.
 */
private class Xiao(vendorId: Int, private val hangs: Long = 0) : ReaderListener {
    val manager = UsbManager()
    val c = UsbDeviceConnection()
    val reader: SerialReader
    @Volatile var plugged = true
    @Volatile var got = 0L
    @Volatile var wrong = 0
    private var expected = 0L
    var dropped = 0  // lines that did not fit into the 8 KB buffer
    var most = 0
    private var idle = 0L
    private var total = 0L
    var sampled = 0L
    var seconds = 0.0
    val idleShare get() = 100.0 * idle / Math.max(total, 1)

    init {
        val d = UsbDevice(UsbInterface(0, 2, UsbEndpoint(3, 128)), UsbInterface(1, 10, UsbEndpoint(2, 0), UsbEndpoint(2, 128)))
        d.vendor = vendorId
        manager.devices["x"] = d
        manager.next = c
        reader = SerialReader("USB", UsbLink(manager, "x"), listOf("s"), this)
        reader.start()
        Thread { board() }.also { it.isDaemon = true; it.priority = Thread.MAX_PRIORITY }.start()
    }

    private fun board() {
        val ring = java.io.ByteArrayOutputStream()
        var fifo: ByteArray? = null
        fun load() {  // up to 64 bytes from the buffer into the USB hardware
            val b = ring.toByteArray()
            val n = Math.min(64, b.size)
            fifo = if (n == 0) null else b.copyOf(n)
            ring.reset()
            ring.write(b, n, b.size - n)
        }
        while (!c.received.toString().contains("s\n")) Thread.sleep(1)
        val start = System.nanoTime()
        var last = start
        var ready = 0.0  // ms: when the sensor has its next sample
        var work = 0.0  // ms of CPU time left for the sample in hand
        while (plugged && !c.received.toString().endsWith("x\n")) {
            java.util.concurrent.locks.LockSupport.parkNanos(50000)
            val now = System.nanoTime()
            val dt = (now - last) / 1e6
            last = now
            val asked = c.polling() && fifo == null
            total += now - last + (dt * 1e6).toLong()
            if (asked) idle += (dt * 1e6).toLong()
            val t = (now - start) / 1e6
            if (work <= 0 && t >= ready) {
                ready = Math.max(ready + CONVERSION, t - CONVERSION)
                work = WORK
            }
            if (work > 0) {
                work -= dt * (if (asked) WORK / POLLED else 1.0)
                if (work <= 0) {
                    val line = "$sampled,${(t * 1000).toLong()},6484800,1474560\n".toByteArray()
                    if (ring.size() + line.size <= 8192) {
                        ring.write(line)
                        sampled++
                    } else dropped++
                    most = Math.max(most, ring.size())
                    if (fifo == null) load()
                }
            }
            while (fifo != null && c.send(fifo!!)) {
                val full = fifo!!.size == 64
                load()
                if (fifo == null && full) c.send(ByteArray(0))  // ends the transfer
            }
        }
        seconds = (System.nanoTime() - start) / 1e9
    }

    override fun onBatch(r: Reader, ch: Int, rows: LongArray, m: Int) {
        for (i in 0 until m) { if (rows[i * ROW] != expected) wrong++; expected = rows[i * ROW] + 1 }
        if (hangs > 0 && got < 500 && got + m >= 500) Thread.sleep(hangs)  // the phone is busy with something else
        got += m
    }
    override fun onMessage(r: Reader, line: String) {}
    override fun onLinked(r: Reader, up: Boolean, address: String) {}
    override fun onSignal(r: Reader, rssi: Int) {}
    override fun onEnded(r: Reader, error: String?) {}

    fun run(ms: Long): Double {
        Thread.sleep(ms)
        reader.requestStop()
        reader.join(3000)
        Thread.sleep(50)
        plugged = false
        return sampled / seconds
    }

    companion object {
        const val CONVERSION = 1000 / 493.0
        const val WORK = 1.0  // ms per sample at full speed
        const val POLLED = 1000 / 335.0  // ms per sample while the host asks all the time
    }
}

fun main() {
    val busy = Xiao(0x2E8A)  // read as a Pico is: requests waiting all the time
    val polled = busy.run(4000)
    check("a XIAO that is asked all the time slows down", polled < 400, "${fix(polled, 0)} Sa/s, asked without having data ${fix(busy.idleShare, 0)} % of the time")
    val x = Xiao(0x303A)
    val rate = x.run(4000)
    check("a XIAO read in turns keeps its rate", rate > 485 && x.idleShare < 5, "${fix(rate, 0)} Sa/s, asked without having data ${fix(x.idleShare, 1)} % of the time")
    check("nothing is lost", x.wrong == 0 && x.dropped == 0 && x.got > x.sampled - 25, "${x.got} of ${x.sampled} samples, at most ${x.most} of 8192 bytes waiting in the board")
    check("clean end", !x.reader.isAlive && x.c.errors.isEmpty() && x.c.closed, x.c.errors.toString())

    val h = Xiao(0x303A, 450)
    val after = h.run(4000)
    check("the phone hangs for 0.45 s", h.wrong == 0 && h.dropped == 0 && h.most > 4096 && after > 485 && h.got > h.sampled - 25, "${h.got} of ${h.sampled} samples, up to ${h.most} bytes waiting, ${fix(after, 0)} Sa/s")

    val a = Run(0.0005)
    Thread.sleep(3000)
    a.reader.requestStop()
    a.reader.join(3000)
    check("2000 samples per second in broken packets", a.n.get() > 3000 && a.wrong == 0, "${a.n.get()} samples, ${a.wrong} wrong, held back ${a.lost.get()} times")
    check("ends on request", !a.reader.isAlive && a.ended == null && a.c.received.toString().endsWith("x\n") && a.c.closed, a.c.received.toString().replace("\n", "|"))
    check("DTR on without RTS, off at the end", a.c.control == listOf("32:0:0", "34:1:0", "34:0:0"), a.c.control.toString())
    check("clean end", a.c.errors.isEmpty() && a.c.claimed.isEmpty(), a.c.errors.toString())

    val q = Run(3600.0)  // a board that sends nothing (e.g. a very slow rate): stopping must still work
    Thread.sleep(400)
    val t = System.nanoTime()
    q.reader.requestStop()
    q.reader.join(3000)
    check("stops while no data comes", !q.reader.isAlive && q.c.errors.isEmpty() && q.c.closed, "${(System.nanoTime() - t) / 1000000} ms ${q.c.errors}")

    val qx = Run(3600.0, 0x303A)
    Thread.sleep(400)
    qx.reader.requestStop()
    qx.reader.join(3000)
    check("a XIAO as well", !qx.reader.isAlive && qx.c.errors.isEmpty() && qx.c.closed, "${qx.c.errors}")

    val u = Run(0.002)
    Thread.sleep(500)
    u.plugged = false
    u.c.unplug()
    u.reader.join(3000)
    check("unplugged", !u.reader.isAlive && u.ended != null && u.ended != "running" && u.c.errors.isEmpty() && u.c.closed, "${u.ended} ${u.c.errors}")

    var slow = 0L
    val errors = ArrayList<String>()
    for (i in 0 until 120) {  // stop at any moment, also while it opens; every second one is a XIAO
        val r = Run(0.001, if (i % 2 == 0) 0x2E8A else 0x303A)
        Thread.sleep(i * 7L % 160)
        val t0 = System.nanoTime()
        r.reader.requestStop()
        r.reader.join(4000)
        slow = Math.max(slow, (System.nanoTime() - t0) / 1000000)
        if (r.reader.isAlive) errors.add("hangs") else if (!r.c.closed) errors.add("left open")
        errors.addAll(r.c.errors)
        r.plugged = false
    }
    check("120 times stopped at any moment", errors.isEmpty(), "longest $slow ms ${errors.distinct()}")
    println(if (bad == 0) "ALL OK" else "$bad FAILED")
    System.exit(if (bad == 0) 0 else 1)
}
