package isobarlogger.core

import java.io.BufferedInputStream
import java.io.BufferedOutputStream
import java.io.DataInputStream
import java.io.DataOutputStream
import java.io.EOFException
import java.io.IOException
import java.net.InetSocketAddress
import java.net.Socket
import java.security.SecureRandom
import java.util.concurrent.LinkedBlockingQueue

// Publishing the live values to a pyleco DataLogger via the LECO data protocol (port of gui/leco.py). pyleco talks
// ZeroMQ; the little of it that is needed here (ZMTP 3.0, NULL security, PUB and DEALER sockets) is written out below, so the
// app needs no native library.

fun defaultLeco(): LinkedHashMap<String, Any?> = obj(
    "enabled" to false,
    "name" to "IsobarLogger",
    "host" to "",  // computer running the Coordinator and the proxy server
    "namespace" to "",  // empty: ask the Coordinator
    "rate" to 50.0  // Hz; ~2x the DataLogger's rate, so each of its data points gets a value
)

private const val COORDINATOR_PORT = 12300
private const val PROXY_PORT = 11100

/** One ZeroMQ connection (client side). */
private class Zmtp(host: String, port: Int, type: String, connectMs: Int, readMs: Int) {
    private val socket = Socket()
    private val input: DataInputStream
    private val output: DataOutputStream

    init {
        try {
            socket.connect(InetSocketAddress(host, port), connectMs)
            socket.tcpNoDelay = true
            socket.soTimeout = readMs
            input = DataInputStream(BufferedInputStream(socket.getInputStream()))
            output = DataOutputStream(BufferedOutputStream(socket.getOutputStream(), 8192))
            // greeting: signature, version 3.0, mechanism NULL, as-server 0, filler
            val g = ByteArray(64)
            g[0] = 0xFF.toByte()
            g[9] = 0x7F
            g[10] = 3
            "NULL".toByteArray().copyInto(g, 12)
            output.write(g)
            output.flush()
            val peer = ByteArray(64)
            input.readFully(peer)
            if (peer[0] != 0xFF.toByte() || peer[10] < 3) throw IOException("not a ZeroMQ 3 or newer server")
            // READY with the socket type
            val body = java.io.ByteArrayOutputStream()
            val d = DataOutputStream(body)
            d.writeByte(5)
            d.writeBytes("READY")
            d.writeByte(11)
            d.writeBytes("Socket-Type")
            d.writeInt(type.length)
            d.writeBytes(type)
            frame(body.toByteArray(), COMMAND)
            output.flush()
            val ready = readFrame()
            if (ready.first and COMMAND == 0 || !String(ready.second, Charsets.ISO_8859_1).startsWith("\u0005READY"))
                throw IOException("the server refused the connection")
        } catch (e: Throwable) {
            close()
            throw e
        }
    }

    private fun frame(b: ByteArray, flags: Int) {
        if (b.size > 255) {
            output.writeByte(flags or LONG)
            output.writeLong(b.size.toLong())
        } else {
            output.writeByte(flags)
            output.writeByte(b.size)
        }
        output.write(b)
    }

    fun send(frames: List<ByteArray>) {
        for ((i, f) in frames.withIndex()) frame(f, if (i < frames.size - 1) MORE else 0)
        output.flush()
    }

    private fun readFrame(): Pair<Int, ByteArray> {
        val flags = input.readUnsignedByte()
        val size = if (flags and LONG != 0) input.readLong() else input.readUnsignedByte().toLong()
        if (size < 0 || size > 1 shl 24) throw IOException("unexpected data")
        val b = ByteArray(size.toInt())
        input.readFully(b)
        return Pair(flags, b)
    }

    /** The next message; commands are skipped. */
    fun receive(): List<ByteArray> {
        val out = ArrayList<ByteArray>()
        while (true) {
            val (flags, b) = readFrame()
            if (flags and COMMAND != 0) continue
            out.add(b)
            if (flags and MORE == 0) return out
        }
    }

    /** For a thread that only listens: a timeout in the middle of a frame would lose its beginning. */
    fun waitForever() {
        socket.soTimeout = 0
    }

    fun close() {
        try {
            socket.close()
        } catch (e: IOException) {
        }
    }

    companion object {
        private const val MORE = 1
        private const val LONG = 2
        private const val COMMAND = 4
    }
}

private val random = SecureRandom()

/** LECO conversation ID: a UUID version 7. */
private fun conversationId(): ByteArray {
    val b = ByteArray(16)
    random.nextBytes(b)
    val ms = System.currentTimeMillis()
    for (i in 0..5) b[i] = (ms shr (40 - 8 * i)).toByte()
    b[6] = ((b[6].toInt() and 0x0F) or 0x70).toByte()
    b[8] = ((b[8].toInt() and 0x3F) or 0x80).toByte()
    return b
}

/** Signs in at the Coordinator for a moment to learn its namespace. */
fun askNamespace(host: String, name: String, port: Int = COORDINATOR_PORT): String {
    val z = Zmtp(host, port, "DEALER", 2000, 2000)
    try {
        fun ask(sender: String, method: String, id: Int): List<ByteArray> {
            val cid = conversationId()
            z.send(listOf(byteArrayOf(0), "COORDINATOR".toByteArray(), sender.toByteArray(),
                cid + byteArrayOf(0, 0, 0, 1),
                "{\"id\":$id,\"method\":\"$method\",\"jsonrpc\":\"2.0\"}".toByteArray()))
            while (true) {
                val m = z.receive()
                if (m.size >= 4 && m[3].size >= 16 && m[3].copyOf(16).contentEquals(cid)) return m
            }
        }
        val m = ask(name, "sign_in", 1)
        val error = Json.obj(m.getOrNull(4)?.let { String(it, Charsets.UTF_8) }).map("error")
        if (error.isNotEmpty()) throw IOException(error.str("message", "sign-in refused"))
        val sender = String(m[2], Charsets.UTF_8)
        val ns = sender.substringBeforeLast('.', "")
        try {
            ask("$ns.$name", "sign_out", 2)
        } catch (e: IOException) {  // it notices by itself when a component is gone
        }
        return ns
    } finally {
        z.close()
    }
}

/**
 * Publishes values as `<namespace>.<name>` through the proxy server. Everything on the network happens in its own thread;
 * publish() never waits.
 */
class LecoPublisher(private val coordinatorPort: Int = COORDINATOR_PORT, private val proxyPort: Int = PROXY_PORT) {
    @Volatile
    var status = Pair("Off", true)
        private set
    @Volatile
    private var worker: Worker? = null
    val active: Boolean get() = worker?.topic != null

    fun start(cfg: Map<String, Any?>) {
        stop()
        if (cfg.str("host", "").trim().isEmpty()) {
            status = Pair("Enter the host: the computer running the Coordinator and the proxy server.", false)
            return
        }
        worker = Worker(cfg).also { it.start() }
    }

    fun stop() {
        worker?.end()
        worker = null
        status = Pair("Off", true)
    }

    fun publish(values: Map<String, Double>) {
        val w = worker ?: return
        if (values.isNotEmpty() && w.topic != null && w.queue.size < 1000) w.queue.offer(values)
    }

    private inner class Worker(cfg: Map<String, Any?>) : Thread("leco") {
        val name1 = cfg.str("name", "").trim().let { if (it.isEmpty()) "IsobarLogger" else it }
        val host = cfg.str("host", "").trim()
        var ns = cfg.str("namespace", "").trim()
        val rate = cfg.num("rate", 50.0)
        val queue = LinkedBlockingQueue<Map<String, Double>>()
        @Volatile
        var topic: String? = null
        @Volatile
        private var ended = false
        @Volatile
        private var link: Zmtp? = null

        init {
            isDaemon = true
        }

        fun end() {
            ended = true
            link?.close()
            interrupt()
        }

        private fun say(text: String, ok: Boolean) {
            if (!ended && worker === this) status = Pair(text, ok)
        }

        override fun run() {
            try {
                while (!ended && ns.isEmpty()) {
                    say("Asking the Coordinator at $host for the namespace …", true)
                    try {
                        // own name for the probe, so it never clashes with a running component
                        ns = askNamespace(host, "${name1}_probe${random.nextInt(1 shl 20)}", coordinatorPort)
                    } catch (e: IOException) {
                        say("No Coordinator answers at $host:$coordinatorPort (${e.message}). Retrying every few seconds; or enter the namespace by hand.", false)
                        sleep(5000)
                    }
                }
                topic = "$ns.$name1"
                while (!ended) {
                    try {
                        connection()
                    } catch (e: IOException) {
                        say("Proxy server at $host:$proxyPort: ${e.message ?: "connection lost"}. Trying again …", false)
                        queue.clear()
                        sleep(1000)
                    }
                }
            } catch (e: InterruptedException) {
            }
        }

        private fun connection() {
            val z = Zmtp(host, proxyPort, "PUB", 3000, 3000)
            link = z
            z.waitForever()
            // The proxy tells which topics somebody wants; a message nobody subscribed to is not sent (as in ZeroMQ).
            val subs = java.util.concurrent.CopyOnWriteArrayList<String>()
            val lost = arrayOfNulls<IOException>(1)
            val me = currentThread()
            val listenerThread = Thread({
                try {
                    while (true) {
                        val b = z.receive()[0]
                        if (b.isEmpty()) continue
                        val t = String(b, 1, b.size - 1, Charsets.UTF_8)
                        if (b[0] == 1.toByte()) subs.add(t) else if (b[0] == 0.toByte()) subs.remove(t)
                    }
                } catch (e: IOException) {
                    lost[0] = if (e is EOFException) IOException("connection closed") else e
                    queue.offer(emptyMap())
                }
            }, "leco-read")
            listenerThread.isDaemon = true
            listenerThread.start()
            try {
                val t = topic!!
                say("Publishing as $t at ${fmtG(rate)} Hz (through the proxy server at $host:$proxyPort)", true)
                while (!ended && !me.isInterrupted) {
                    val v = queue.take()
                    lost[0]?.let { throw it }
                    if (v.isEmpty() || subs.none { t.startsWith(it) }) continue
                    z.send(listOf(t.toByteArray(), conversationId() + byteArrayOf(0), Json.write(v).toByteArray()))
                }
            } finally {
                z.close()
            }
        }
    }
}
