package isobarlogger.core

import java.io.BufferedReader
import java.io.InputStream
import java.io.InputStreamReader

/** An entry of the event log: a pulse, a note or an alarm. NaN: not measured. */
class Event(val kind: String, val t: Double, val text: String = "") {
    var id = 0L
    var peak = Double.NaN  // Pa, signed
    var fwhmMs = Double.NaN
    var riseMs = Double.NaN  // 10-90 %
    var durS = Double.NaN
    var peak2 = Double.NaN
    var delayMs = Double.NaN  // sensor 2 behind sensor 1
    var cls = ""
}

private fun classify(e: Event): String {
    if (e.fwhmMs < 110) return "impulsive"
    val a = Math.abs(e.peak)
    return if (a >= 40) "strong" else if (a >= 15) "medium" else if (a >= 8) "small" else "weak"
}

/**
 * Door and window pulses in sensor 1's pressure, found as the data comes in (port of gui/events.py):
 *   - x = p low-passed at 10 Hz (4th-order Butterworth, zero phase) minus a 5 s running median.
 *   - An event is every stretch with |x| > threshold; stretches closer than 1.5 s merge.
 * The filter and the median need data on both sides, so the detector works 3 s behind the newest sample and reports an
 * event once it has been quiet for 1.5 s. Its position is a time, so dropping old samples does not disturb it.
 */
class EventDetector(var threshold: Double = DEFAULT_THRESHOLD) {
    private var doneT = Double.NaN  // processed up to this time
    private var openS = Double.NaN  // event in progress: first and last time above the threshold
    private var openE = Double.NaN

    fun reset() {
        doneT = Double.NaN
        openS = Double.NaN
    }

    /** Detection is off: keep the position current, so switching on does not report old pulses. */
    fun skipTo(t: Double) {
        doneT = t
        openS = Double.NaN
    }

    fun update(st: DataStore, st2: DataStore?): List<Event> {
        val none = emptyList<Event>()
        if (st.n < 100) return none
        val fs = sampleRate(st)
        if (!isNum(fs)) return none
        if (doneT.isNaN() || doneT < st.get(C_T, 0)) doneT = st.get(C_T, 0) + 1.0  // the very first second has no left context
        var head = st.last(C_T) - PAD_S
        if (head <= doneT) return none
        val a = st.indexAt(doneT)
        var b = st.indexAt(head)
        if (b - a > MAX_STEP) {
            b = a + MAX_STEP
            head = st.get(C_T, b)
        }
        if (b <= a) return none
        val w0 = st.indexAt(st.get(C_T, a) - PAD_S)
        val w1 = Math.min(st.indexAt(st.get(C_T, b - 1) + PAD_S) + 1, st.n)
        val x = baselineFree(st.slice(C_P, w0, w1), fs)
        val t = st.slice(C_T, a, b)
        val found = ArrayList<DoubleArray>()
        for (i in t.indices) {
            if (!(Math.abs(x[a - w0 + i]) > threshold)) continue
            if (!openS.isNaN() && t[i] - openE > MERGE_S) {
                found.add(doubleArrayOf(openS, openE))
                openS = Double.NaN
            }
            if (openS.isNaN()) openS = t[i]
            openE = t[i]
        }
        if (!openS.isNaN() && head - openE > MERGE_S) {
            found.add(doubleArrayOf(openS, openE))
            openS = Double.NaN
        }
        doneT = head
        return found.map { measure(st, st2, it[0], it[1], fs) }
    }

    /** Features of the event between ts and te (first and last time above the threshold). */
    private fun measure(st: DataStore, st2: DataStore?, ts: Double, te: Double, fs: Double): Event {
        val w0 = st.indexAt(ts - PAD_S)
        val w1 = Math.min(st.indexAt(te + PAD_S) + 1, st.n)
        val t = st.slice(C_T, w0, w1)
        val x = baselineFree(st.slice(C_P, w0, w1), fs)
        val a = searchLeft(t, ts)
        val b = Math.max(searchRight(t, te), a + 1)
        var pk = a
        for (i in a until b) if (Math.abs(x[i]) > Math.abs(x[pk])) pk = i
        val peak = x[pk]
        val sgn = if (peak >= 0) 1.0 else -1.0
        val amp = Math.abs(peak)
        var l = pk
        var r = pk
        while (l > 0 && sgn * x[l] > amp / 2) l--
        while (r < x.size - 1 && sgn * x[r] > amp / 2) r++
        var l90 = pk
        while (l90 > 0 && sgn * x[l90] > 0.9 * amp) l90--
        var l10 = l90
        while (l10 > 0 && sgn * x[l10] > 0.1 * amp) l10--
        val e = Event("pulse", t[pk])
        e.peak = peak
        e.fwhmMs = (t[r] - t[l]) * 1e3
        e.riseMs = (t[l90] - t[l10]) * 1e3
        e.durS = te - ts
        if (st2 != null && st2.n > 100) {
            val fs2 = sampleRate(st2)
            val v0 = st2.indexAt(ts - PAD_S)
            val v1 = Math.min(st2.indexAt(te + PAD_S) + 1, st2.n)
            if (v1 - v0 > 100 && isNum(fs2)) {
                val t2 = st2.slice(C_T, v0, v1)
                val x2 = baselineFree(st2.slice(C_P, v0, v1), fs2)
                var j = -1
                for (i in t2.indices) if (t2[i] >= ts - 0.5 && t2[i] <= te + 0.5) {
                    if (j < 0 || Math.abs(x2[i]) > Math.abs(x2[j])) j = i
                }
                if (j >= 0) {
                    e.peak2 = x2[j]
                    e.delayMs = delay(t, x, t2, x2, ts, te, fs) * 1e3
                }
            }
        }
        e.cls = classify(e)
        return e
    }

    /**
     * Lag of sensor 2 behind sensor 1 (s): maximum of the cross-correlation of the two baseline-free signals over the
     * event, refined by a parabola. More robust than the difference of the peak times.
     */
    private fun delay(t: DoubleArray, x: DoubleArray, t2: DoubleArray, x2: DoubleArray, ts: Double, te: Double, fs: Double): Double {
        val i0 = searchLeft(t, ts - 0.3)
        val i1 = searchRight(t, te + 0.8)
        val len = i1 - i0
        if (len < 10) return Double.NaN
        val a = DoubleArray(len) { x[i0 + it] }
        val ma = meanOf(a)
        for (i in a.indices) a[i] -= ma
        val grid = DoubleArray(t.size) { interp(t[0] + it / fs, t2, x2) }  // sensor 2 on sensor 1's grid
        val m = (MAX_LAG_S * fs).toInt()
        val c = DoubleArray(2 * m + 1) { Double.NEGATIVE_INFINITY }
        for (k in c.indices) {
            val j0 = i0 + k - m
            if (j0 < 0 || j0 + len > grid.size) continue
            var mean = 0.0
            for (i in 0 until len) mean += grid[j0 + i]
            if (mean.isNaN()) continue
            mean /= len
            var s = 0.0
            for (i in 0 until len) s += a[i] * (grid[j0 + i] - mean)
            c[k] = s
        }
        var k = 0
        for (i in c.indices) if (c[i] > c[k]) k = i
        if (!isNum(c[k])) return Double.NaN
        var shift = 0.0
        if (k > 0 && k < c.size - 1 && isNum(c[k - 1]) && isNum(c[k + 1])) {
            val den = c[k - 1] - 2 * c[k] + c[k + 1]
            if (den != 0.0) shift = 0.5 * (c[k - 1] - c[k + 1]) / den
        }
        return (k - m + shift) / fs
    }

    companion object {
        const val DEFAULT_THRESHOLD = 5.0  // Pa
        private const val LOWPASS_HZ = 10.0
        private const val BASELINE_S = 5.0
        private const val MERGE_S = 1.5
        private const val PAD_S = 3.0  // context on both sides of the processed stretch
        private const val MAX_STEP = 400_000  // samples per update (an opened file is worked through in steps)
        private const val MAX_LAG_S = 0.25

        fun sampleRate(st: DataStore): Double {
            val m = meanSpacing(st.slice(C_DT, st.n - 2000, st.n))
            return if (m > 0) 1e3 / m else Double.NaN
        }

        /** 10 Hz low-pass minus a 5 s running median (on decimated data, interpolated back). */
        fun baselineFree(p: DoubleArray, fs: Double): DoubleArray {
            val x = if (LOWPASS_HZ < 0.45 * fs && p.size > 60) filtfilt(butterLowpass(4, LOWPASS_HZ, fs), p) else p.copyOf()
            val dec = Math.max((fs / 50).toInt(), 1)
            val size = Math.max((BASELINE_S * fs / dec).toInt(), 1) or 1
            val base = runningMedian(DoubleArray((x.size + dec - 1) / dec) { x[it * dec] }, size)
            for (i in x.indices) {
                val k = i / dec
                val b = if (k + 1 < base.size) base[k] + (base[k + 1] - base[k]) * (i - k * dec) / dec else base[base.size - 1]
                x[i] -= b
            }
            return x
        }

        /** NaN outside xs. */
        fun interp(x: Double, xs: DoubleArray, ys: DoubleArray): Double {
            if (xs.isEmpty() || !(x >= xs[0]) || x > xs[xs.size - 1]) return Double.NaN
            val i = searchRight(xs, x) - 1
            if (i >= xs.size - 1) return ys[xs.size - 1]
            return ys[i] + (ys[i + 1] - ys[i]) * (x - xs[i]) / (xs[i + 1] - xs[i])
        }
    }
}

// ---- events files, the format of the desktop viewer ----

object EventFile {
    val FIELDS = listOf("kind", "clock", "t", "class", "peak", "fwhm_ms", "rise_ms", "dur_s", "peak2", "delay_ms", "text")
    val HEADER = FIELDS.joinToString(",") + "\r\n"

    private fun quote(s: String): String =
        if (s.any { it == ',' || it == '"' || it == '\n' || it == '\r' }) "\"" + s.replace("\"", "\"\"") + "\"" else s

    private fun n(x: Double, d: Int) = if (isNum(x)) fix(x, d) else ""

    /** One line; `shift` is added to the time if the file counts from another midnight than the event. */
    fun row(e: Event, midnight: Double?, shift: Double = 0.0): String = listOf(
        e.kind, clockText(midnight, e.t + shift, 3), fix(e.t + shift, 6), e.cls, n(e.peak, 3), n(e.fwhmMs, 3), n(e.riseMs, 3),
        n(e.durS, 3), n(e.peak2, 3), n(e.delayMs, 3), quote(e.text)
    ).joinToString(",") + "\r\n"

    /** The time of an entry counts from the midnight of the file it belongs to. */
    fun read(input: InputStream): List<Event> {
        val out = ArrayList<Event>()
        val rows = csv(BufferedReader(InputStreamReader(input, Charsets.UTF_8)))
        if (rows.isEmpty()) return out
        val head = rows[0]
        for (r in rows.subList(1, rows.size)) {
            fun f(name: String): String {
                val i = head.indexOf(name)
                return if (i >= 0 && i < r.size) r[i] else ""
            }
            val t = toDouble(f("t"), Double.NaN)
            if (t.isNaN()) continue
            val e = Event(f("kind"), t, f("text"))
            e.cls = f("class")
            e.peak = toDouble(f("peak"), Double.NaN)
            e.fwhmMs = toDouble(f("fwhm_ms"), Double.NaN)
            e.riseMs = toDouble(f("rise_ms"), Double.NaN)
            e.durS = toDouble(f("dur_s"), Double.NaN)
            e.peak2 = toDouble(f("peak2"), Double.NaN)
            e.delayMs = toDouble(f("delay_ms"), Double.NaN)
            out.add(e)
        }
        return out
    }

    private fun csv(r: BufferedReader): List<List<String>> {
        val rows = ArrayList<List<String>>()
        var row = ArrayList<String>()
        val cell = StringBuilder()
        var quoted = false
        val s = r.readText()
        var i = 0
        while (i < s.length) {
            val c = s[i++]
            if (quoted) {
                if (c != '"') cell.append(c)
                else if (i < s.length && s[i] == '"') { cell.append('"'); i++ }
                else quoted = false
            } else if (c == '"') quoted = true
            else if (c == ',' || c == '\n') {
                row.add(cell.toString())
                cell.setLength(0)
                if (c == '\n') {
                    if (row.size > 1) rows.add(row)
                    row = ArrayList()
                }
            } else if (c != '\r') cell.append(c)
        }
        return rows  // an unfinished last line is left out
    }
}
