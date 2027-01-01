package isobarlogger.viewer

import android.hardware.usb.UsbConstants
import android.hardware.usb.UsbDevice
import android.hardware.usb.UsbDeviceConnection
import android.hardware.usb.UsbEndpoint
import android.hardware.usb.UsbInterface
import android.hardware.usb.UsbManager
import android.hardware.usb.UsbRequest
import isobarlogger.core.SerialLink
import java.io.IOException
import java.nio.ByteBuffer

/**
 * USB serial port (CDC ACM), the kind that the Teensy, the Pico and the XIAO have. Android has no driver for them, but lets
 * an app talk to the device itself.
 *
 * Several read requests are always waiting in the kernel, so no data is lost while the app is busy. (bulkTransfer() with a
 * timeout would be simpler, but loses data when the timeout strikes in the middle of a transfer.)
 *
 * The XIAO is the exception. A waiting request makes the phone ask the board for data without a break, and with Arduino core
 * 3.3.13 every such question interrupts the board's processor (github.com/espressif/arduino-esp32/issues/13141). That can
 * leave too little time to read the sensor at full rate. So an Espressif board is read in turns: collect everything, then
 * leave the board alone for PAUSE_MS. Its 8 KB buffer holds more than half a second of data at 493 samples per second.
 */
class UsbLink(private val manager: UsbManager, private val deviceName: String) : SerialLink {
    private class Part(val request: UsbRequest, val buffer: ByteBuffer) {
        var pending = false  // the kernel has it
        fun queue(): Boolean {
            pending = request.queue(buffer, SIZE)
            return pending
        }
    }

    private val lock = Object()
    private var connection: UsbDeviceConnection? = null
    private var control = 0  // number of the control interface
    private var output: UsbEndpoint? = null
    private var parts: List<Part> = emptyList()
    private var claimed: List<UsbInterface> = emptyList()
    private var inTurns = false
    private var reading = false
    @Volatile
    private var closed = false

    override fun open() {
        val device = manager.deviceList[deviceName] ?: throw IOException("the board is not plugged in any more")
        val data = dataInterface(device) ?: throw IOException("this USB device has no serial port")
        // the control interface belongs right before the data interface
        val comm = interfaces(device).lastOrNull { it.interfaceClass == UsbConstants.USB_CLASS_COMM && it.id < data.id }
        val c = manager.openDevice(device) ?: throw IOException("Android refuses the connection")
        synchronized(lock) {
            connection = c
            if (closed) {
                release()
                throw IOException("cancelled")
            }
            claimed = listOf(comm, data).filterNotNull()
            for (i in claimed) if (!c.claimInterface(i, true)) throw IOException("another app uses the board")
            control = comm?.id ?: 0
            // 115200 baud, 8N1. The boards ignore the rate, except for special ones that start their bootloader.
            val coding = byteArrayOf(0x00, 0xC2.toByte(), 0x01, 0x00, 0, 0, 8)
            c.controlTransfer(TO_INTERFACE, SET_LINE_CODING, 0, control, coding, coding.size, 1000)
            lines(DTR)
            var input: UsbEndpoint? = null
            for (k in 0 until data.endpointCount) {
                val e = data.getEndpoint(k)
                if (e.type != UsbConstants.USB_ENDPOINT_XFER_BULK) continue
                if (e.direction == UsbConstants.USB_DIR_IN) input = e else output = e
            }
            inTurns = device.vendorId == ESPRESSIF
            // Two for a turn: the board's hardware holds one line ready, which ends the first request; the second one gets
            // everything that has piled up behind it.
            parts = List(if (inTurns) 2 else REQUESTS) { Part(UsbRequest(), ByteBuffer.allocate(SIZE)) }
            for (p in parts) {
                if (!p.request.initialize(c, input)) throw IOException("cannot read from the board")
                p.request.clientData = p
                if (!p.queue()) throw IOException("cannot read from the board")
            }
        }
    }

    /** DTR tells the board that somebody listens. RTS stays off: RTS without DTR resets a XIAO. */
    private fun lines(value: Int) {
        connection?.controlTransfer(TO_INTERFACE, SET_CONTROL_LINE_STATE, value, control, null, 0, 1000)
    }

    override fun read(b: ByteArray): Int {
        val c: UsbDeviceConnection
        synchronized(lock) {
            if (closed) return -1
            c = connection ?: return -1
            reading = true
        }
        try {
            while (true) {
                if (parts.none { it.pending } && !nextTurn()) return -1
                val r = c.requestWait() ?: return -1  // unplugged
                val p = r.clientData as? Part ?: continue
                p.pending = false
                val n = p.buffer.position()
                System.arraycopy(p.buffer.array(), 0, b, 0, n)
                p.buffer.clear()
                // a full buffer: there is more, so the turn goes on
                if ((!inTurns || n == SIZE) && !queue(p)) return -1
                if (n > 0) return n
            }
        } finally {
            synchronized(lock) {
                reading = false
                if (closed) release()
            }
        }
    }

    /** Hands a request to the kernel, unless the link is being closed: close() must have cancelled every one of them. */
    private fun queue(p: Part): Boolean = synchronized(lock) { !closed && p.queue() }

    /** Leaves the board alone for a moment, then asks it again. */
    private fun nextTurn(): Boolean {
        val end = System.nanoTime() + PAUSE_MS * 1000000L
        synchronized(lock) {
            while (!closed) {
                val ms = (end - System.nanoTime() + 999999) / 1000000
                if (ms <= 0) break
                lock.wait(ms)  // close() wakes it
            }
        }
        return parts.all { queue(it) }
    }

    override fun write(b: ByteArray) {
        val c = connection
        val out = output
        if (closed || c == null || out == null) throw IOException("not connected")
        var at = 0
        while (at < b.size) {
            val n = c.bulkTransfer(out, b, at, b.size - at, 1000)
            if (n <= 0) throw IOException("the board does not take commands")
            at += n
        }
    }

    override fun close() {
        synchronized(lock) {
            if (!closed) {
                closed = true
                lock.notifyAll()
                if (connection != null) {
                    lines(0)
                    for (p in parts) p.request.cancel()  // wakes read()
                }
            }
            if (!reading) release()  // otherwise read() does it when it returns
        }
    }

    private fun release() {
        val c = connection ?: return
        connection = null
        // Collect every cancelled request before its memory is freed; they are all finished, so this does not block.
        while (parts.any { it.pending }) {
            val r = c.requestWait() ?: break
            (r.clientData as? Part)?.pending = false
        }
        for (p in parts) p.request.close()
        for (i in claimed) c.releaseInterface(i)
        c.close()
    }

    companion object {
        private const val REQUESTS = 8
        private const val SIZE = 4096
        private const val ESPRESSIF = 0x303A
        private const val PAUSE_MS = 10  // the core takes the port for closed when nobody asks for much longer than 20 ms
        private const val TO_INTERFACE = 0x21
        private const val SET_LINE_CODING = 0x20
        private const val SET_CONTROL_LINE_STATE = 0x22
        private const val DTR = 1

        private fun interfaces(d: UsbDevice) = (0 until d.interfaceCount).map { d.getInterface(it) }

        /** The interface with the data of the serial port, null if the device has none. */
        fun dataInterface(d: UsbDevice): UsbInterface? = interfaces(d).firstOrNull { i ->
            i.interfaceClass == UsbConstants.USB_CLASS_CDC_DATA && (0 until i.endpointCount).map { i.getEndpoint(it) }
                .filter { it.type == UsbConstants.USB_ENDPOINT_XFER_BULK }.map { it.direction }.toSet().size == 2
        }
    }
}
