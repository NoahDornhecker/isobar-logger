package isobarlogger.core

// Datasheet numbers for the predictions (port of gui/sensor_specs.py).
//
// BMP280 (BST-BMP280-DS001): conversion time typ = 1 + 2*osr_t + 2*osr_p + 0.5 ms; noise table.
// BME280 (BST-BME280-DS002): the same core plus 2*osr_h + 0.5 ms with humidity on; BMP280 noise table.
// BMP581 (BST-BMP581-DS004): conversion time = t_p(osr_p) + t_t(osr_t); noise at IIR off (Table 9);
//                            IIR -3 dB bandwidth normalised to the output rate (Table 10).

private val OSR280 = intArrayOf(1, 2, 4, 8, 16)
private val IIR280 = intArrayOf(0, 2, 4, 8, 16)
private val N280 = arrayOf(  // Pa RMS; rows osr_p, columns IIR off, 2, 4, 8, 16
    doubleArrayOf(3.3, 1.9, 1.2, 0.9, 0.4),
    doubleArrayOf(2.6, 1.5, 1.0, 0.6, 0.4),
    doubleArrayOf(2.1, 1.2, 0.8, 0.5, 0.3),
    doubleArrayOf(1.6, 1.0, 0.6, 0.4, 0.2),
    doubleArrayOf(1.3, 0.8, 0.5, 0.4, 0.2)
)
private val OSR581 = intArrayOf(1, 2, 4, 8, 16, 32, 64, 128)
private val TP581 = doubleArrayOf(1.0, 1.7, 2.9, 5.4, 10.4, 20.4, 40.4, 80.4)
private val TT581 = doubleArrayOf(1.0, 1.1, 1.5, 2.1, 3.3, 5.8, 10.8, 20.8)
private val N581 = doubleArrayOf(0.78, 0.58, 0.41, 0.30, 0.21, 0.15, 0.11, 0.08)
private val IIR581 = intArrayOf(0, 1, 3, 7, 15, 31, 63, 127)
private val BW581 = doubleArrayOf(0.1147, 0.0459, 0.0212, 0.01025, 0.005041, 0.00250, 0.00125)

private fun at(options: IntArray, v: Int): Int {
    val i = options.indexOf(v)
    if (i < 0) throw IllegalArgumentException("$v is not an option")
    return i
}

class Spec(
    val key: String,
    val name: String,
    val osr: IntArray,
    val iir: IntArray,
    val addrs: List<String>,
    val osrH: IntArray  // humidity oversampling options (0 = off); empty: no humidity
) {
    private val bmx get() = key != "bmp581"

    fun convMs(osrP: Int, osrT: Int, osrH: Int): Double =
        if (bmx) 1 + 2.0 * osrT + 2.0 * osrP + 0.5 + (if (osrH > 0) 2.0 * osrH + 0.5 else 0.0)
        else TP581[at(OSR581, osrP)] + TT581[at(OSR581, osrT)]

    /** Pole a of y[n] = a*y[n-1] + (1-a)*x[n]. */
    fun iirPole(c: Int): Double = when {
        c <= 0 -> 0.0
        bmx -> (c - 1.0) / c
        else -> c / (c + 1.0)
    }

    /** Pa RMS. */
    fun noisePa(osrP: Int, iir: Int): Double {
        if (bmx) return N280[at(OSR280, osrP)][at(IIR280, iir)]
        val a = iirPole(iir)
        return N581[at(OSR581, osrP)] * Math.sqrt((1 - a) / (1 + a))
    }

    fun noiseFromTable(iir: Int): Boolean = bmx || iir == 0

    /** -3 dB frequency / sample rate, NaN if the filter is off. */
    fun f3dbNorm(iir: Int): Double {
        if (iir <= 0) return Double.NaN
        if (!bmx) return BW581[at(IIR581, iir) - 1]
        val a = iirPole(iir)
        val cosw = 1 - (1 - a) * (1 - a) / (2 * a)
        return Math.acos(Math.max(-1.0, Math.min(1.0, cosw))) / (2 * Math.PI)
    }
}

val SPECS: Map<String, Spec> = linkedMapOf(
    "bmp280" to Spec("bmp280", "BMP280", OSR280, IIR280, listOf("0x77", "0x76"), IntArray(0)),
    "bme280" to Spec("bme280", "BME280", OSR280, IIR280, listOf("0x77", "0x76"), intArrayOf(0, 1, 2, 4, 8, 16)),
    "bmp581" to Spec("bmp581", "BMP581", OSR581, IIR581, listOf("0x47", "0x46"), IntArray(0))
)

fun snapDown(value: Int, options: IntArray): Int {
    var best = options[0]
    for (o in options) if (o <= value) best = o
    return best
}

class Prediction(
    val convMs: Double, val maxRate: Double, val rate: Double, val noisePa: Double,
    val noiseIsEstimate: Boolean,
    val density: Double,  // Pa/sqrt(Hz), one-sided, of the unfiltered white noise
    val f3db: Double  // Hz, NaN: filter off
)

fun predict(sensor: String, osrP: Int, osrT: Int, iir: Int, rate: Double, osrH: Int = 0): Prediction {
    val sp = SPECS[sensor] ?: throw IllegalArgumentException("unknown sensor $sensor")
    val conv = sp.convMs(osrP, osrT, if (sp.osrH.isNotEmpty()) osrH else 0)
    val fmax = 1e3 / conv
    val f = if (rate <= 0) fmax else Math.min(rate, fmax)
    val fn = sp.f3dbNorm(iir)
    return Prediction(conv, fmax, f, sp.noisePa(osrP, iir), !sp.noiseFromTable(iir),
        sp.noisePa(osrP, 0) / Math.sqrt(f / 2), if (fn.isNaN()) Double.NaN else fn * f)
}
