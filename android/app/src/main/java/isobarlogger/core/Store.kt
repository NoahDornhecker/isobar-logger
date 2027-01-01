package isobarlogger.core

import java.io.File
import java.io.RandomAccessFile
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.nio.DoubleBuffer
import java.nio.channels.FileChannel

// All raw samples of one sensor, in columns.
//
// A phone gives an app a few hundred MB of heap at most, and an hour at 500 Sa/s takes about 90 MB. So the
// samples live in memory-mapped scratch files in the app's cache folder: the kernel keeps in RAM what is used and
// writes the rest out. The files are deleted right after they are opened, so nothing stays behind.

const val CHUNK = 1 shl 15  // samples per chunk; data is dropped in whole chunks
private const val CHUNK_BITS = 15
private const val MASK = CHUNK - 1

// Columns
const val C_T = 0  // time of day: seconds since midnight UTC of the day the record started
const val C_P = 1  // Pa
const val C_TEMP = 2  // degC
const val C_RH = 3  // %, only a BME280
const val C_DT = 4  // spacing to the previous sample, ms
const val C_SEQ = 5  // sample number from the firmware
const val C_CS = 6  // running sum of p - ref, for the display filters
const val C_DP12 = 7  // p - p2
const val C_PAVG = 8  // (p + p2) / 2
const val STORED = 9
const val C_LP = 9  // computed when read: moving average of p over the low-pass time
const val C_HP = 10  // computed when read: p minus its moving average over the high-pass time
const val COLUMNS = 11

/** Hands out buffers of one chunk each. */
class Arena(private val dir: File?, private val reserveBytes: Long = 400L shl 20) {
    private val free = ArrayList<DoubleBuffer>()
    private var files = 0

    /** True once the disk had no room for more: the caller should drop the oldest samples. */
    @Volatile
    var full = false
        private set

    @Synchronized
    fun take(): DoubleBuffer {
        if (free.isEmpty()) grow()
        return free.removeAt(free.size - 1)
    }

    @Synchronized
    fun give(b: DoubleBuffer) {
        free.add(b)
        full = false
    }

    private fun grow() {
        val bytes = SEGMENT_CHUNKS * CHUNK * 8
        if (dir != null) {
            try {
                dir.mkdirs()
                if (dir.usableSpace > reserveBytes + bytes) {
                    val f = File(dir, "samples-${System.nanoTime()}-${files++}.tmp")
                    RandomAccessFile(f, "rw").use { raf ->
                        f.delete()
                        // really allocate it: writing to a mapped page of a full disk would crash the process
                        val zeros = ByteArray(1 shl 20)
                        var n = 0
                        while (n < bytes) {
                            raf.write(zeros, 0, Math.min(zeros.size, bytes - n))
                            n += zeros.size
                        }
                        split(raf.channel.map(FileChannel.MapMode.READ_WRITE, 0, bytes.toLong()))
                    }
                    return
                }
            } catch (e: Exception) {
                // fall through to the heap
            }
            full = true
        }
        free.add(DoubleBuffer.allocate(CHUNK))
    }

    private fun split(m: ByteBuffer) {
        m.order(ByteOrder.nativeOrder())
        for (i in SEGMENT_CHUNKS - 1 downTo 0) {
            m.limit((i + 1) * CHUNK * 8)
            m.position(i * CHUNK * 8)
            free.add(m.slice().order(ByteOrder.nativeOrder()).asDoubleBuffer())
        }
    }

    companion object {
        private const val SEGMENT_CHUNKS = 64  // 16 MB
    }
}

/**
 * Min/max pyramid of one chunk of one column, so long records plot without scanning every sample and still show every
 * extremum. Level L holds blocks of BASE * 4^L samples; the last level is the whole chunk.
 */
private class Pyramid {
    val mins = Array(LEVELS) { DoubleArray(CHUNK / size(it)) }
    val maxs = Array(LEVELS) { DoubleArray(CHUNK / size(it)) }
    var done = 0  // samples covered by complete blocks of level 0

    companion object {
        const val BASE = 128
        const val LEVELS = 5
        fun size(level: Int) = BASE shl (2 * level)
    }
}

private class Chunk {
    val cols = arrayOfNulls<DoubleBuffer>(STORED)  // null: no values (NaN)
    val env = arrayOfNulls<Pyramid>(COLUMNS)
}

class Series(val x: DoubleArray, val y: DoubleArray)

class DataStore(private val arena: Arena) {
    private var chunks = ArrayList<Chunk>()
    var n = 0
        private set

    /** Index where the current time base starts; t is sorted from here on. */
    var runStart = 0
        private set

    /** Samples dropped at the front so far (memory limit). */
    var dropped = 0L
        private set

    // display filters
    private var ref = 0.0
    var lowpass = 0.1
        private set
    var highpass = 10.0
        private set

    fun clear() {
        for (c in chunks) release(c)
        chunks = ArrayList()
        n = 0
        runStart = 0
        dropped = 0
    }

    private fun release(c: Chunk) {
        for (b in c.cols) if (b != null) arena.give(b)
    }

    private fun buffer(c: Chunk, col: Int): DoubleBuffer {
        var b = c.cols[col]
        if (b == null) {
            b = arena.take()
            for (i in 0 until CHUNK) b.put(i, Double.NaN)
            c.cols[col] = b
        }
        return b
    }

    /** Appends m rows. rh may be null (no humidity). */
    fun append(t: DoubleArray, p: DoubleArray, temp: DoubleArray, rh: DoubleArray?, dt: DoubleArray, seq: DoubleArray, m: Int) {
        if (m == 0) return
        if (n > 0 && t[0] < get(C_T, n - 1)) runStart = n
        if (n == 0) ref = p[0]
        var sum = if (n == 0) 0.0 else get(C_CS, n - 1)
        var done = 0
        while (done < m) {
            val at = n and MASK
            if (at == 0 && n shr CHUNK_BITS == chunks.size) chunks.add(Chunk())
            val c = chunks[n shr CHUNK_BITS]
            val k = Math.min(m - done, CHUNK - at)
            write(c, C_T, at, t, done, k)
            write(c, C_P, at, p, done, k)
            write(c, C_TEMP, at, temp, done, k)
            if (rh != null) write(c, C_RH, at, rh, done, k)
            write(c, C_DT, at, dt, done, k)
            write(c, C_SEQ, at, seq, done, k)
            val cs = buffer(c, C_CS)
            for (i in 0 until k) {
                sum += p[done + i] - ref
                cs.put(at + i, sum)
            }
            n += k
            done += k
        }
    }

    private fun write(c: Chunk, col: Int, at: Int, x: DoubleArray, from: Int, k: Int) {
        val b = buffer(c, col)
        b.position(at)
        b.put(x, from, k)
    }

    /** Overwrites values from `start` on (dp12, pavg). */
    fun put(col: Int, start: Int, x: DoubleArray, m: Int) {
        var done = 0
        while (done < m) {
            val i = start + done
            val c = chunks[i shr CHUNK_BITS]
            val at = i and MASK
            val k = Math.min(m - done, CHUNK - at)
            write(c, col, at, x, done, k)
            val e = c.env[col]
            if (e != null) e.done = Math.min(e.done, at / Pyramid.BASE * Pyramid.BASE)
            done += k
        }
    }

    /** Forgets old samples, in whole chunks. Returns how many. */
    fun dropFront(k: Int): Int {
        val whole = Math.min(k, n) shr CHUNK_BITS
        if (whole <= 0) return 0
        for (i in 0 until whole) release(chunks[i])
        chunks = ArrayList(chunks.subList(whole, chunks.size))
        val m = whole shl CHUNK_BITS
        n -= m
        dropped += m
        runStart = Math.max(runStart - m, 0)
        return m
    }

    fun get(col: Int, i: Int): Double {
        if (col >= STORED) {
            val one = DoubleArray(1)
            read(col, i, i + 1, one)
            return one[0]
        }
        val b = chunks[i shr CHUNK_BITS].cols[col] ?: return Double.NaN
        return b.get(i and MASK)
    }

    fun last(col: Int): Double = if (n == 0) Double.NaN else get(col, n - 1)

    /** Copies the values [a, b) of a column to out. */
    fun read(col: Int, a: Int, b: Int, out: DoubleArray, at: Int = 0) {
        if (col == C_LP) return readFilter(lowpass, false, a, b, out, at)
        if (col == C_HP) return readFilter(highpass, true, a, b, out, at)
        var i = a
        var o = at
        while (i < b) {
            val from = i and MASK
            val k = Math.min(b - i, CHUNK - from)
            val buf = chunks[i shr CHUNK_BITS].cols[col]
            if (buf == null) {
                java.util.Arrays.fill(out, o, o + k, Double.NaN)
            } else {
                buf.position(from)
                buf.get(out, o, k)
            }
            i += k
            o += k
        }
    }

    fun slice(col: Int, a: Int, b: Int): DoubleArray {
        val a1 = Math.max(a, 0)
        val b1 = Math.min(b, n)
        val out = DoubleArray(Math.max(b1 - a1, 0))
        if (out.isNotEmpty()) read(col, a1, b1, out)
        return out
    }

    // ---- display filters ----

    fun setFilters(low: Double, high: Double) {
        if (low != lowpass) for (c in chunks) c.env[C_LP] = null
        if (high != highpass) for (c in chunks) c.env[C_HP] = null
        lowpass = low
        highpass = high
    }

    /**
     * Causal moving average of p over (t_i - window, t_i], or p minus it. The running sum makes every window two
     * lookups and a division, however long it is. Exact for uneven spacing: windows are found by time.
     */
    private fun readFilter(window: Double, minus: Boolean, a: Int, b: Int, out: DoubleArray, at: Int) {
        if (b <= a) return
        if (window <= 0) {
            read(C_P, a, b, out, at)
            if (minus) for (i in 0 until b - a) out[at + i] = 0.0
            return
        }
        var s = searchTimeRight(get(C_T, a) - window, 0, a + 1)
        for (i in a until b) {
            val lo = get(C_T, i) - window
            if (i > a && get(C_T, i) < get(C_T, i - 1)) s = searchTimeRight(lo, 0, i + 1)  // time base restarted
            while (s < i && get(C_T, s) <= lo) s++
            val mean = (get(C_CS, i) - get(C_CS, s) + (get(C_P, s) - ref)) / (i - s + 1) + ref
            out[at + i - a] = if (minus) get(C_P, i) - mean else mean
        }
    }

    // ---- finding times ----

    private fun searchTimeRight(t: Double, a: Int, b: Int): Int {
        var lo = a
        var hi = b
        while (lo < hi) {
            val m = (lo + hi) ushr 1
            if (get(C_T, m) <= t) lo = m + 1 else hi = m
        }
        return Math.min(lo, b - 1)
    }

    /** Index of the first sample at or after time t (within the current time base). */
    fun indexAt(t: Double): Int {
        var lo = runStart
        var hi = n
        while (lo < hi) {
            val m = (lo + hi) ushr 1
            if (get(C_T, m) < t) lo = m + 1 else hi = m
        }
        return lo
    }

    /** Index of the first sample within the last `seconds` (0 for everything). */
    fun startOfLast(seconds: Double): Int = if (seconds <= 0 || n == 0) 0 else indexAt(get(C_T, n - 1) - seconds)

    // ---- plotting ----

    /** Brings the pyramid of one chunk up to date; len: samples in it. */
    private fun pyramid(ci: Int, col: Int, len: Int): Pyramid {
        val c = chunks[ci]
        val e = c.env[col] ?: Pyramid().also { c.env[col] = it }
        val upTo = len / Pyramid.BASE * Pyramid.BASE
        if (e.done >= upTo) return e
        val x = DoubleArray(upTo - e.done)
        val first = (ci shl CHUNK_BITS) + e.done
        read(col, first, first + x.size, x)
        var from = e.done / Pyramid.BASE
        var to = upTo / Pyramid.BASE
        for (k in from until to) {
            var lo = Double.NaN
            var hi = Double.NaN
            val o = (k - from) * Pyramid.BASE
            for (i in o until o + Pyramid.BASE) {
                val v = x[i]
                if (!(v >= lo)) lo = if (v.isNaN()) lo else v
                if (!(v <= hi)) hi = if (v.isNaN()) hi else v
            }
            e.mins[0][k] = lo
            e.maxs[0][k] = hi
        }
        for (lv in 1 until Pyramid.LEVELS) {
            from /= 4
            to /= 4
            for (k in from until to) {
                var lo = Double.NaN
                var hi = Double.NaN
                for (i in 4 * k until 4 * k + 4) {
                    lo = fmin(lo, e.mins[lv - 1][i])
                    hi = fmax(hi, e.maxs[lv - 1][i])
                }
                e.mins[lv][k] = lo
                e.maxs[lv][k] = hi
            }
        }
        e.done = upTo
        return e
    }

    private class Out(size: Int) {
        val idx = Doubles(size)
        val lo = Doubles(size)
        val hi = Doubles(size)
        fun add(i: Int, a: Double, b: Double) {
            idx.add(i.toDouble())
            lo.add(a)
            hi.add(b)
        }
    }

    /** Min and max of the raw samples in blocks of k. */
    private fun rawBlocks(col: Int, a: Int, b: Int, k: Int, out: Out) {
        if (b <= a) return
        val x = slice(col, a, b)
        var i = 0
        while (i < x.size) {
            var lo = Double.NaN
            var hi = Double.NaN
            val e = Math.min(i + k, x.size)
            for (j in i until e) {
                lo = fmin(lo, x[j])
                hi = fmax(hi, x[j])
            }
            out.add(a + i, lo, hi)
            i = e
        }
    }

    /**
     * What to plot of [a, b) on `width` pixels: indices and values, raw if short, else a min/max envelope with two points
     * per block and 1 to 4 blocks per pixel.
     */
    fun envelope(col: Int, a: Int, b: Int, width: Int): Pair<DoubleArray, DoubleArray> {
        val m = b - a
        if (m <= 0) return Pair(DoubleArray(0), DoubleArray(0))
        if (m <= Math.max(RAW_LIMIT, 4 * width)) return Pair(DoubleArray(m) { (a + it).toDouble() }, slice(col, a, b))
        val k = m / width
        val out = Out(4 * width + 64)
        if (k < Pyramid.BASE) {
            rawBlocks(col, a, b, k, out)
        } else {
            var lv = 0
            while (lv < Pyramid.LEVELS - 1 && Pyramid.size(lv + 1) <= k) lv++
            val size = Pyramid.size(lv)
            val ca = (a + size - 1) / size
            val cb = b / size
            rawBlocks(col, a, Math.min(ca * size, b), size, out)
            val per = CHUNK / size
            var q = ca
            while (q < cb) {
                val ci = q / per
                val e = pyramid(ci, col, Math.min(n - (ci shl CHUNK_BITS), CHUNK))
                val end = Math.min(cb, (ci + 1) * per)
                while (q < end) {
                    out.add(q * size, e.mins[lv][q % per], e.maxs[lv][q % per])
                    q++
                }
            }
            if (cb >= ca) rawBlocks(col, cb * size, b, size, out)
        }
        val c = out.idx.n
        val x = DoubleArray(2 * c)
        val y = DoubleArray(2 * c)
        for (i in 0 until c) {
            x[2 * i] = out.idx.a[i]
            x[2 * i + 1] = out.idx.a[i]
            y[2 * i] = out.lo.a[i]
            y[2 * i + 1] = out.hi.a[i]
        }
        return Pair(x, y)
    }

    /** Min and max of the whole column (NaN if empty). */
    fun limits(col: Int): Pair<Double, Double> {
        var lo = Double.NaN
        var hi = Double.NaN
        for (v in envelope(col, 0, n, 64).second) {
            lo = fmin(lo, v)
            hi = fmax(hi, v)
        }
        return Pair(lo, hi)
    }

    /** Mean and standard deviation of the finite values in [a, b). */
    fun meanStd(col: Int, a: Int, b: Int): Pair<Double, Double> {
        val x = DoubleArray(Math.min(8192, Math.max(b - a, 0)))
        var c = 0L
        var mean = 0.0
        var m2 = 0.0
        var i = a
        while (i < b) {
            val k = Math.min(x.size, b - i)
            read(col, i, i + k, x)
            for (j in 0 until k) if (isNum(x[j])) {
                c++
                val d = x[j] - mean
                mean += d / c
                m2 += d * (x[j] - mean)
            }
            i += k
        }
        return if (c == 0L) Pair(Double.NaN, Double.NaN) else Pair(mean, Math.sqrt(m2 / c))
    }

    companion object {
        const val RAW_LIMIT = 4000
        fun fmin(a: Double, b: Double): Double = if (a.isNaN()) b else if (b.isNaN()) a else Math.min(a, b)
        fun fmax(a: Double, b: Double): Double = if (a.isNaN()) b else if (b.isNaN()) a else Math.max(a, b)
    }
}
