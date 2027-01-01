package isobarlogger.core

import java.util.Arrays

/**
 * Counts what is missing in a record, from the sample spacings and the sequence numbers (port of gui/dropouts.py).
 *
 *   lost lines      The board numbers its samples; numbers that never arrived were lost on USB or WiFi.
 *   missed samples  Samples the board never took. They have no number; only the spacing dt shows them.
 *
 * A spacing is a possible gap from 1.5 times the usual one on. "Usual" is the median of the neighbours before and
 * after, whichever is longer. If the board only read a sample late, the next spacings are shorter by the same amount;
 * that shortfall is taken off before counting.
 */
class Dropouts {
    private var done = 0
    var lost = 0L
        private set
    var missed = 0L
        private set
    var gaps = 0
        private set
    var longest = 0.0  // ms
        private set
    var lastT = Double.NaN  // time (s) and spacing (ms) of the last gap
        private set
    var lastDt = Double.NaN
        private set

    fun reset(start: Int = 0) {
        done = start
        lost = 0
        missed = 0
        gaps = 0
        longest = 0.0
        lastT = Double.NaN
        lastDt = Double.NaN
    }

    /** The store dropped its first k samples. */
    fun shift(k: Int) {
        done = Math.max(done - k, 0)
    }

    fun update(st: DataStore) {
        while (st.n - K > done) {
            val stop = Math.min(st.n - K, done + STEP)
            scan(st, done, stop)
            done = stop
        }
    }

    private fun scan(st: DataStore, a: Int, b: Int) {
        val dt = st.slice(C_DT, a, b)
        val len = b - a
        val m = len / BLOCK * BLOCK
        // quick selection: clearly longer than the short spacings around (10 % quantile per block)
        val low = DoubleArray((len + BLOCK - 1) / BLOCK)
        val tmp = DoubleArray(BLOCK)
        for (k in 0 until m / BLOCK) {
            System.arraycopy(dt, k * BLOCK, tmp, 0, BLOCK)
            Arrays.sort(tmp)
            low[k] = tmp[BLOCK / 10]
        }
        if (m < len) {  // the rest, with its neighbours: it may be a single sample
            val rest = st.slice(C_DT, Math.max(a + m - K, 0), b + K)
            Arrays.sort(rest)
            low[m / BLOCK] = rest[rest.size / 10]
        }
        var prev = if (a > 0) st.get(C_SEQ, a - 1) else Double.NaN
        val seq = st.slice(C_SEQ, a, b)
        for (i in 0 until len) {
            var jump = if (prev.isNaN()) 0.0 else seq[i] - prev - 1
            prev = seq[i]
            if (!(jump > 0) || !isNum(dt[i])) jump = 0.0  // a new run starts with dt = NaN
            lost += jump.toLong()
            if (!isNum(dt[i]) || dt[i] <= 1.4 * low[i / BLOCK]) continue
            gap(st, a + i, dt[i], jump)
        }
    }

    private fun gap(st: DataStore, i: Int, d: Double, jump: Double) {
        val after = around(st, i + 1, i + K + 1)
        val usual = DataStore.fmax(around(st, i - K, i), after)
        if (!(d >= 1.5 * usual)) return
        var short = 0.0
        for (j in i + 1..i + CATCH_UP) if (j < st.n) {
            val s = after - st.get(C_DT, j)
            if (s > 0) short += s
        }
        val hidden = Math.rint((d - short) / usual) - 1 - jump
        if (hidden > 0) {
            missed += hidden.toLong()
            gaps++
            longest = Math.max(longest, d)
            lastT = st.get(C_T, i)
            lastDt = d
        }
    }

    private fun around(st: DataStore, a: Int, b: Int): Double = median(st.slice(C_DT, a, b))

    companion object {
        private const val K = 8  // neighbours on each side; the newest K samples wait until theirs have arrived
        private const val CATCH_UP = 3  // spacings after a late read that make up for it
        private const val BLOCK = 512
        private const val STEP = 1 shl 18

        fun summary(lost: Long, watches: List<Dropouts>): String {
            var missed = 0L
            var gaps = 0
            for (w in watches) {
                missed += w.missed
                gaps += w.gaps
            }
            if (lost == 0L && gaps == 0) return "No gaps"
            var text = if (lost > 0) "${grouped(lost)} lost line${if (lost == 1L) "" else "s"}" else "No lost lines"
            if (gaps > 0) text += " · ${grouped(missed)} missed sample${if (missed == 1L) "" else "s"} (${grouped(gaps)} gap${plural(gaps)})"
            return text
        }
    }
}
