package isobarlogger.core

import java.io.File
import java.math.BigDecimal
import java.math.MathContext
import java.math.RoundingMode
import java.text.SimpleDateFormat
import java.util.Arrays
import java.util.Date
import java.util.Locale
import java.util.TimeZone

// Small helpers used everywhere. No Android classes in this package: it also runs on a desktop JVM (see desktop/).

fun nowS(): Double = System.currentTimeMillis() / 1000.0

/** Monotonic clock in seconds. */
fun monoS(): Double = System.nanoTime() / 1e9

fun lower(s: String): String = (s as java.lang.String).toLowerCase(Locale.ROOT)
fun upper(s: String): String = (s as java.lang.String).toUpperCase(Locale.ROOT)

fun isNum(x: Double): Boolean = !x.isNaN() && !x.isInfinite()

fun toDouble(s: String?, default: Double = 0.0): Double = try {
    if (s == null || s.isEmpty()) default else java.lang.Double.parseDouble(s)
} catch (e: NumberFormatException) {
    default
}

fun toInt(s: String?, default: Int = 0): Int = try {
    if (s == null || s.isEmpty()) default else Integer.parseInt(s)
} catch (e: NumberFormatException) {
    default
}

fun plural(n: Int): String = if (n == 1) "" else "s"

/** Fixed decimals, always with a point. */
fun fix(x: Double, decimals: Int, sign: Boolean = false): String =
    String.format(Locale.ROOT, (if (sign) "%+." else "%.") + decimals + "f", x)

/** Like C's %.<digits>g: significant digits, no trailing zeros, exponent for very large or small values. */
fun fmtG(x: Double, digits: Int = 6): String {
    if (x.isNaN()) return "nan"
    if (x.isInfinite()) return if (x > 0) "inf" else "-inf"
    if (x == 0.0) return "0"
    val b = BigDecimal(x).round(MathContext(digits, RoundingMode.HALF_EVEN))
    val exp = b.precision() - b.scale() - 1
    if (exp < -4 || exp >= digits) {
        val m = b.scaleByPowerOfTen(-exp).stripTrailingZeros().toPlainString()
        return m + "e" + (if (exp < 0) "-" else "+") + String.format(Locale.ROOT, "%02d", Math.abs(exp))
    }
    return if (b.signum() == 0) "0" else b.stripTrailingZeros().toPlainString()
}

/** 1 234 567, with thin non-breaking spaces. */
fun grouped(n: Long): String {
    val s = Math.abs(n).toString()
    val out = StringBuilder(if (n < 0) "-" else "")
    for (i in s.indices) {
        if (i > 0 && (s.length - i) % 3 == 0) out.append('\u202F')
        out.append(s[i])
    }
    return out.toString()
}

fun grouped(n: Int): String = grouped(n.toLong())

/** 101 325.42 */
fun fmtPa(p: Double): String {
    if (!isNum(p)) return "–"
    val s = fix(Math.abs(p), 2)
    return (if (p < 0) "-" else "") + grouped(s.substring(0, s.length - 3).toLong()) + s.substring(s.length - 3)
}

// ---- time ----

private fun format(pattern: String, epochMs: Long, utc: Boolean): String {
    val f = SimpleDateFormat(pattern, Locale.ROOT)
    if (utc) f.timeZone = TimeZone.getTimeZone("UTC")
    return f.format(Date(epochMs))
}

/** Local time for file names: 2026-12-30_164612 */
fun fileStamp(epoch: Double = nowS()): String = format("yyyy-MM-dd_HHmmss", (epoch * 1000).toLong(), false)

fun utcDay(epoch: Double): String = format("yyyy-MM-dd", Math.round(epoch * 1000), true)

fun parseStamp(s: String, pattern: String, utc: Boolean): Double? = try {
    val f = SimpleDateFormat(pattern, Locale.ROOT)
    f.isLenient = false
    if (utc) f.timeZone = TimeZone.getTimeZone("UTC")
    f.parse(s)!!.time / 1000.0
} catch (e: Exception) {
    null
}

/** Epoch time of the midnight (UTC) that starts the UTC day of `epoch`. */
fun utcMidnight(epoch: Double): Double = Math.floor(epoch / 86400.0) * 86400.0

/** Local clock time of t (seconds since the record's UTC midnight). */
fun clockText(midnight: Double?, t: Double, decimals: Int = 1): String {
    if (midnight == null || !isNum(t)) return fix(t, decimals) + " s"
    val us = Math.floor((midnight + t) * 1e6)
    val sec = Math.floor(us / 1e6)
    var frac = (us / 1e6 - sec)
    var s = sec
    if (decimals == 0) return format("HH:mm:ss", (s * 1000).toLong(), false)
    val scale = Math.pow(10.0, decimals.toDouble())
    frac = Math.rint(frac * scale) / scale
    if (frac >= 1.0) {
        frac -= 1.0
        s += 1.0
    }
    return format("HH:mm:ss", (s * 1000).toLong(), false) + fix(frac, decimals).substring(1)
}

// ---- arrays ----

/** Growable array of doubles. */
class Doubles(capacity: Int = 1024) {
    var a = DoubleArray(capacity)
    var n = 0
    fun add(x: Double) {
        if (n == a.size) a = Arrays.copyOf(a, Math.max(16, n * 2))
        a[n++] = x
    }
    fun array(): DoubleArray = Arrays.copyOf(a, n)
}

/** Median of the finite values (NaN if there are none); mean of the middle two for an even count. */
fun median(x: DoubleArray, a: Int = 0, b: Int = x.size): Double {
    val y = DoubleArray(b - a)
    var n = 0
    for (i in a until b) if (isNum(x[i])) y[n++] = x[i]
    if (n == 0) return Double.NaN
    Arrays.sort(y, 0, n)
    return if (n % 2 == 1) y[n / 2] else 0.5 * (y[n / 2 - 1] + y[n / 2])
}

fun meanOf(x: DoubleArray): Double {
    var s = 0.0
    var n = 0
    for (v in x) if (isNum(v)) {
        s += v
        n++
    }
    return if (n == 0) Double.NaN else s / n
}

/** First index in the sorted x[a, b) with x[i] >= v. */
fun searchLeft(x: DoubleArray, v: Double, a: Int = 0, b: Int = x.size): Int {
    var lo = a
    var hi = b
    while (lo < hi) {
        val m = (lo + hi) ushr 1
        if (x[m] < v) lo = m + 1 else hi = m
    }
    return lo
}

/** First index in the sorted x[a, b) with x[i] > v. */
fun searchRight(x: DoubleArray, v: Double, a: Int = 0, b: Int = x.size): Int {
    var lo = a
    var hi = b
    while (lo < hi) {
        val m = (lo + hi) ushr 1
        if (x[m] <= v) lo = m + 1 else hi = m
    }
    return lo
}

// ---- text files ----

fun readText(f: File): String? = try {
    if (f.exists()) String(f.readBytes(), Charsets.UTF_8) else null
} catch (e: Exception) {
    null
}
