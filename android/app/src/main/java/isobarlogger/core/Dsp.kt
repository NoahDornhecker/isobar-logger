package isobarlogger.core

import java.util.Arrays

// Signal processing for the event detection and the analysis, with the same conventions as the scipy functions that the
// desktop viewer uses (checked against them in desktop/).

/** One biquad: b0 + b1 z^-1 + b2 z^-2 over 1 + a1 z^-1 + a2 z^-2. */
class Biquad(val b0: Double, val b1: Double, val b2: Double, val a1: Double, val a2: Double)

/** Butterworth low-pass of an even order as biquads (scipy.signal.butter, output="sos"). */
fun butterLowpass(order: Int, hz: Double, fs: Double): Array<Biquad> {
    val w = Math.tan(Math.PI * hz / fs)
    return Array(order / 2) { i ->
        // pole pair of the analog prototype: s^2 + 2 sin(theta) s + 1
        val q = 2 * Math.sin(Math.PI * (2 * i + 1) / (2.0 * order))
        val n = 1 + q * w + w * w
        val g = w * w / n
        Biquad(g, 2 * g, g, 2 * (w * w - 1) / n, (1 - q * w + w * w) / n)
    }
}

/** Forward and backward, zero phase, with the odd extension and the initial conditions of scipy's sosfiltfilt. */
fun filtfilt(sos: Array<Biquad>, x: DoubleArray): DoubleArray {
    val pad = 3 * (2 * sos.size + 1)
    if (x.size <= pad) return x.copyOf()
    val n = x.size
    val y = DoubleArray(n + 2 * pad)
    for (i in 0 until pad) {
        y[i] = 2 * x[0] - x[pad - i]
        y[pad + n + i] = 2 * x[n - 1] - x[n - 2 - i]
    }
    System.arraycopy(x, 0, y, pad, n)
    run(sos, y)
    reverse(y)
    run(sos, y)
    reverse(y)
    return Arrays.copyOfRange(y, pad, pad + n)
}

private fun reverse(y: DoubleArray) {
    var i = 0
    var j = y.size - 1
    while (i < j) {
        val v = y[i]
        y[i++] = y[j]
        y[j--] = v
    }
}

/** In place, starting in the steady state of the first value. */
private fun run(sos: Array<Biquad>, y: DoubleArray) {
    var level = y[0]
    for (s in sos) {
        val gain = (s.b0 + s.b1 + s.b2) / (1 + s.a1 + s.a2)
        var z2 = (s.b2 - s.a2 * gain) * level
        var z1 = (s.b1 - s.a1 * gain) * level + z2
        for (i in y.indices) {
            val v = y[i]
            val o = s.b0 * v + z1
            z1 = s.b1 * v - s.a1 * o + z2
            z2 = s.b2 * v - s.a2 * o
            y[i] = o
        }
        level *= gain
    }
}

/** Running median over an odd number of values, edges repeated (scipy.ndimage.median_filter, mode="nearest"). */
fun runningMedian(x: DoubleArray, size: Int): DoubleArray {
    val n = x.size
    if (n == 0) return x
    val h = size / 2
    val win = DoubleArray(size)
    fun at(i: Int) = x[Math.max(0, Math.min(n - 1, i))]
    for (i in 0 until size) win[i] = at(i - h)
    Arrays.sort(win)
    val out = DoubleArray(n)
    out[0] = win[h]
    for (i in 1 until n) {
        val old = at(i - 1 - h)
        val new = at(i + h)
        if (old != new) {
            var p = Arrays.binarySearch(win, old)
            if (p < 0) p = -p - 1
            val q = searchLeft(win, new)
            if (q > p) {
                System.arraycopy(win, p + 1, win, p, q - 1 - p)
                win[q - 1] = new
            } else {
                System.arraycopy(win, q, win, q + 1, p - q)
                win[q] = new
            }
        }
        out[i] = win[h]
    }
    return out
}

/**
 * Mean sample spacing, leaving out gaps (more than 1.5 x the median); NaN if there is none. Not the median itself: the
 * spacings alternate between values ~40-70 us apart, and the median is just one of them (up to 1 % off).
 */
fun meanSpacing(dt: DoubleArray): Double {
    val limit = 1.5 * median(dt)
    var s = 0.0
    var n = 0
    for (v in dt) if (isNum(v) && v <= limit) {
        s += v
        n++
    }
    return if (n == 0) Double.NaN else s / n
}

/** Straight line through (x, y): offset and slope. */
fun lineFit(x: DoubleArray, y: DoubleArray, n: Int = y.size): Pair<Double, Double> {
    var mx = 0.0
    var my = 0.0
    for (i in 0 until n) {
        mx += x[i]
        my += y[i]
    }
    mx /= n
    my /= n
    var sxx = 0.0
    var sxy = 0.0
    for (i in 0 until n) {
        sxx += (x[i] - mx) * (x[i] - mx)
        sxy += (x[i] - mx) * (y[i] - my)
    }
    val slope = if (sxx > 0) sxy / sxx else 0.0
    return Pair(my - slope * mx, slope)
}

/** Standard deviation about a straight line (two degrees of freedom taken off). */
fun detrendedStd(t: DoubleArray, y: DoubleArray): Double {
    if (y.size < 3) return Double.NaN
    val x = DoubleArray(t.size) { t[it] - t[0] }
    val (a, b) = lineFit(x, y)
    var s = 0.0
    var m = 0.0
    val r = DoubleArray(y.size) { y[it] - a - b * x[it] }
    for (v in r) m += v
    m /= r.size
    for (v in r) s += (v - m) * (v - m)
    return Math.sqrt(s / (y.size - 2))
}

/** In-place radix-2 FFT. */
class Fft(private val n: Int) {
    private val cos = DoubleArray(n / 2) { Math.cos(2 * Math.PI * it / n) }
    private val sin = DoubleArray(n / 2) { -Math.sin(2 * Math.PI * it / n) }

    fun run(re: DoubleArray, im: DoubleArray) {
        var j = 0
        for (i in 1 until n) {
            var bit = n shr 1
            while (j and bit != 0) {
                j = j xor bit
                bit = bit shr 1
            }
            j = j xor bit
            if (i < j) {
                var v = re[i]
                re[i] = re[j]
                re[j] = v
                v = im[i]
                im[i] = im[j]
                im[j] = v
            }
        }
        var len = 2
        while (len <= n) {
            val half = len / 2
            val step = n / len
            var i = 0
            while (i < n) {
                var k = 0
                for (a in i until i + half) {
                    val b = a + half
                    val xr = re[b] * cos[k] - im[b] * sin[k]
                    val xi = re[b] * sin[k] + im[b] * cos[k]
                    re[b] = re[a] - xr
                    im[b] = im[a] - xi
                    re[a] += xr
                    im[a] += xi
                    k += step
                }
                i += len
            }
            len *= 2
        }
    }
}
