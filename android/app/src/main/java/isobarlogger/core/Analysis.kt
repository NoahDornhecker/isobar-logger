package isobarlogger.core

// Noise and stability (port of gui/analysis.py): amplitude spectral density (Welch: Hann windows, 50 % overlap, linear
// detrend per segment, one-sided, unit/sqrt(Hz)) and overlapping Allan deviation. Both assume evenly spaced samples; gaps
// in the values are bridged by linear interpolation.

class AnalysisResult(val n: Int, val fs: Double, val span: Double) {
    var f = DoubleArray(0)
    var asd = DoubleArray(0)
    var tau = DoubleArray(0)
    var adev = DoubleArray(0)
    var floor = Double.NaN
    var adevMin = Double.NaN
    var tauMin = Double.NaN
    var sigma = Double.NaN
}

fun fillGaps(x: DoubleArray) {
    var last = -1
    for (i in x.indices) {
        if (!isNum(x[i])) continue
        if (last < 0) for (j in 0 until i) x[j] = x[i]
        else for (j in last + 1 until i) x[j] = x[last] + (x[i] - x[last]) * (j - last) / (i - last)
        last = i
    }
    if (last >= 0) for (j in last + 1 until x.size) x[j] = x[last]
}

/** Frequencies without 0 and the density at them. */
fun welchAsd(x: DoubleArray, fs: Double, segments: Int = 8): Pair<DoubleArray, DoubleArray> {
    val n = x.size
    val want = Math.max(n / (segments / 2 + 0.5), 64.0)
    var nper = 64
    while (nper * 2 <= want && nper < 1 shl 20) nper *= 2
    val win = DoubleArray(nper) { 0.5 - 0.5 * Math.cos(2 * Math.PI * it / nper) }
    var w2 = 0.0
    for (w in win) w2 += w * w
    val acc = DoubleArray(nper / 2 + 1)
    val re = DoubleArray(nper)
    val im = DoubleArray(nper)
    val idx = DoubleArray(nper) { it.toDouble() }
    val fft = Fft(nper)
    var count = 0
    var a = 0
    while (a + nper <= n) {
        System.arraycopy(x, a, re, 0, nper)
        val (o, s) = lineFit(idx, re)
        for (i in 0 until nper) {
            re[i] = (re[i] - o - s * i) * win[i]
            im[i] = 0.0
        }
        fft.run(re, im)
        for (i in acc.indices) acc[i] += re[i] * re[i] + im[i] * im[i]
        count++
        a += nper / 2
    }
    val scale = 1.0 / (Math.max(count, 1) * fs * w2)
    val f = DoubleArray(nper / 2) { (it + 1) * fs / nper }
    val d = DoubleArray(nper / 2) { Math.sqrt(acc[it + 1] * scale * (if (it + 1 < nper / 2) 2 else 1)) }
    return Pair(f, d)
}

fun allanDeviation(x: DoubleArray, fs: Double, perDecade: Int = 8): Pair<DoubleArray, DoubleArray> {
    val n = x.size
    if (n < 8) return Pair(DoubleArray(0), DoubleArray(0))
    val mean = meanOf(x)
    val phase = DoubleArray(n + 1)
    var c = 0.0
    for (i in 0 until n) {
        c += x[i] - mean
        phase[i + 1] = c
    }
    val mMax = Math.max((n - 1) / 3, 1)
    val top = Math.log10(mMax.toDouble())
    val points = Math.max((perDecade * top).toInt() + 1, 2)
    val taus = Doubles(64)
    val devs = Doubles(64)
    var last = 0
    for (i in 0 until points) {
        val m = Math.rint(Math.pow(10.0, top * i / (points - 1))).toInt()
        if (m == last) continue
        last = m
        val e = n + 1 - 2 * m
        var s = 0.0
        for (k in 0 until e) {
            val d = phase[k + 2 * m] - 2 * phase[k + m] + phase[k]
            s += d * d
        }
        val tau = m / fs
        taus.add(tau)
        devs.add(Math.sqrt(s / e / (2 * tau * tau)) / fs)
    }
    return Pair(taus.array(), devs.array())
}

/** Everything the panel shows. dt: spacing in ms; x is changed (gaps filled). */
fun analyze(dtMeanMs: Double, span: Double, x: DoubleArray): AnalysisResult {
    val fs = if (dtMeanMs > 0) 1e3 / dtMeanMs else Double.NaN
    val r = AnalysisResult(x.size, fs, span)
    if (x.size < 64 || !isNum(fs)) return r
    fillGaps(x)
    val (f, asd) = welchAsd(x, fs)
    r.f = f
    r.asd = asd
    val (tau, adev) = allanDeviation(x, fs)
    r.tau = tau
    r.adev = adev
    // white-noise floor: median between fs/20 and fs/4 (above drift, below the Nyquist roll-off)
    val sel = Doubles()
    for (i in f.indices) if (f[i] > fs / 20 && f[i] < fs / 4) sel.add(asd[i])
    r.floor = median(sel.a, 0, sel.n)
    for (i in adev.indices) if (r.adevMin.isNaN() || adev[i] < r.adevMin) {
        r.adevMin = adev[i]
        r.tauMin = tau[i]
    }
    val m = meanOf(x)
    var s = 0.0
    for (v in x) s += (v - m) * (v - m)
    r.sigma = Math.sqrt(s / (x.size - 1))
    return r
}
