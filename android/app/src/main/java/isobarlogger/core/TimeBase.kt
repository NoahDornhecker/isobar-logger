package isobarlogger.core

/**
 * One unwrapped time axis for both sensors: seconds since midnight UTC, the time base of the pyleco DataLogger.
 *
 * Both sensors carry micros() stamps of the same board clock (32 bit, wraps every 71.6 min). Each is unwrapped
 * separately, relative to the first stamp of the run, so the two axes line up. A run is anchored to the phone's clock when
 * its first batch arrives (the newest sample of that batch is "now"); from then on the board's clock counts, so the
 * spacing stays exact. After midnight t keeps counting past 86400. A new run never starts before the last one ended.
 */
class TimeBase(private var tEnd: Double = Double.NaN, var midnight: Double? = null, private val clock: () -> Double = { nowS() }) {
    private var started = false
    private var originRaw = 0L
    private var originT = 0.0
    private val seen = BooleanArray(3)
    private val lastRaw = LongArray(3)
    private val lastU = LongArray(3)

    fun newRun() {
        started = false
        seen.fill(false)
    }

    /** Times (s) and spacings (ms; NaN for the sensor's first sample of the run) of the stamps raw[0, m). */
    fun unwrap(ch: Int, raw: LongArray, m: Int, t: DoubleArray, dtMs: DoubleArray) {
        if (!started) {
            started = true
            originRaw = raw[0]
            val now = clock()
            val mid = midnight ?: utcMidnight(now).also { midnight = it }
            originT = now - mid - ((raw[m - 1] - raw[0]) and WRAP) / 1e6
            if (!tEnd.isNaN()) originT = Math.max(originT, tEnd)
        }
        val first = !seen[ch]
        if (first) {
            seen[ch] = true
            lastRaw[ch] = raw[0]
            // signed: the other sensor's first stamp may be slightly earlier than the origin
            lastU[ch] = ((raw[0] - originRaw + HALF) and WRAP) - HALF
        }
        var u = lastU[ch]
        var prev = lastRaw[ch]
        for (i in 0 until m) {
            val d = (raw[i] - prev) and WRAP
            u += d
            prev = raw[i]
            t[i] = originT + u / 1e6
            dtMs[i] = d / 1e3
        }
        if (first) dtMs[0] = Double.NaN
        lastRaw[ch] = prev
        lastU[ch] = u
        tEnd = if (tEnd.isNaN()) t[m - 1] else Math.max(tEnd, t[m - 1])
    }

    companion object {
        private const val WRAP = 0xFFFFFFFFL
        private const val HALF = 1L shl 31
    }
}
