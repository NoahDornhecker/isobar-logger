package isobarlogger.core

import java.io.File
import java.io.FileInputStream
import java.io.InputStream
import java.io.OutputStream
import java.util.zip.GZIPInputStream

// The CSV format of the desktop viewer: '#' header lines, then t_s,p_Pa,T_degC,RH_pct,dt_ms,seq per sample.

const val CSV_COLUMNS = "t_s,p_Pa,T_degC,RH_pct,dt_ms,seq"
val FILE_COLS = intArrayOf(C_T, C_P, C_TEMP, C_RH, C_DT, C_SEQ)
private val DECIMALS = intArrayOf(6, 6, 6, 4, 3, 0, 6)  // the last one: dp12
private val SCALE = doubleArrayOf(1.0, 10.0, 100.0, 1e3, 1e4, 1e5, 1e6)

fun timeLine(midnight: Double): String = "t_s = seconds since midnight UTC of ${utcDay(midnight)}"

fun headerText(lines: List<String>): String = lines.joinToString("") { "# $it\n" }

/** Text buffer that formats numbers with fixed decimals like C's printf, only much faster than String.format. */
class RowBuffer(private val out: OutputStream) {
    private val b = ByteArray(1 shl 16)
    private var n = 0
    private val digits = ByteArray(24)

    /** One line from rows[k][i] for the columns k. */
    fun row(cols: Array<DoubleArray>, i: Int) {
        if (n > b.size - 256) flush()
        for (k in cols.indices) {
            if (k > 0) b[n++] = COMMA
            number(cols[k][i], DECIMALS[k])
        }
        b[n++] = NEWLINE
    }

    private fun number(v: Double, decimals: Int) {
        if (!isNum(v)) {
            b[n++] = 'n'.toByteCode()
            b[n++] = 'a'.toByteCode()
            b[n++] = 'n'.toByteCode()
            return
        }
        val scaled = Math.rint(Math.abs(v) * SCALE[decimals])  // half to even, like printf
        if (scaled > 9e17) {
            for (c in fix(v, decimals)) b[n++] = c.toByteCode()
            return
        }
        var x = scaled.toLong()
        if (v < 0 || (v == 0.0 && 1 / v < 0)) b[n++] = '-'.toByteCode()
        var k = 0
        while (x > 0 || k <= decimals) {
            digits[k++] = (ZERO + (x % 10).toInt()).toByte()
            x /= 10
        }
        while (k > 0) {
            if (k == decimals) b[n++] = POINT
            b[n++] = digits[--k]
        }
    }

    fun flush() {
        out.write(b, 0, n)
        n = 0
    }

    companion object {
        private const val ZERO = 48
        private const val COMMA: Byte = 44
        private const val POINT: Byte = 46
        private const val NEWLINE: Byte = 10
    }
}

private fun Char.toByteCode(): Byte = (this - '\u0000').toByte()

// ---- reading ----

/** A file to open: on disk or behind the system's file picker. */
interface Source {
    val name: String
    fun open(): InputStream
    /** A file with this name next to it, if it exists (and may be read). */
    fun sibling(name: String): Source?
    /** For telling files apart. */
    val id: String
}

class DiskSource(val file: File) : Source {
    override val name: String get() = file.name
    override fun open(): InputStream = FileInputStream(file)
    override fun sibling(name: String): Source? = File(file.parentFile, name).let { if (it.exists()) DiskSource(it) else null }
    override val id: String get() = file.path
}

/** 'x.csv.gz' / 'x.csv' -> 'x' */
fun stripExt(name: String): String {
    for (ext in arrayOf(".csv.gz", ".csv")) if (lower(name).endsWith(ext)) return name.substring(0, name.length - ext.length)
    return name
}

fun isGz(name: String) = lower(name).endsWith(".gz")

private fun companion(s: Source, suffix: String, picked: List<Source>): Source? {
    val stem = stripExt(s.name)
    for (ext in arrayOf(".csv", ".csv.gz")) {
        val want = stem + suffix + ext
        for (p in picked) if (p.name == want) return p
        val f = s.sibling(want)
        if (f != null) return f
    }
    return null
}

/** What the header of a file says. */
class RecordHead(val source: Source) {
    var info: Map<String, String> = emptyMap()
    val boards = LinkedHashMap<String, String>()
    var midnight = Double.NaN
    var saved = Double.NaN
    var first = Double.NaN  // time of the first sample, NaN: no samples
}

class Record(
    val midnight: Double, val info1: Map<String, String>, val info2: Map<String, String>,
    val boards: Map<String, String>, val files: List<String>, val events: List<Event>, val store: DataStore, val store2: DataStore
)

/** Lines of a file as bytes. */
private class Lines(input: InputStream, private val acceptTorn: Boolean) {
    private val src = input
    val buf = ByteArray(1 shl 16)
    private var end = 0
    private var pos = 0
    var a = 0  // the current line is buf[a, b)
    var b = 0
    var bytes = 0L

    fun next(): Boolean {
        var i = pos
        while (true) {
            while (i < end) {
                if (buf[i] == 10.toByte()) {
                    a = pos
                    b = i
                    pos = i + 1
                    return true
                }
                i++
            }
            if (pos > 0) {
                System.arraycopy(buf, pos, buf, 0, end - pos)
                end -= pos
                i -= pos
                pos = 0
            }
            if (end == buf.size) {  // no text file
                end = 0
                i = 0
            }
            val k = src.read(buf, end, buf.size - end)
            if (k < 0) {
                // A last line without its end was being written when the app stopped: leave it out.
                if (!acceptTorn || end == pos) return false
                a = pos
                b = end
                pos = end
                return true
            }
            bytes += k
            end += k
        }
    }

    fun text() = String(buf, a, b - a, Charsets.UTF_8).trim()
}

private val POW10 = DoubleArray(23) { java.lang.Double.parseDouble("1e$it") }

/** Parses up to `out.size` comma-separated numbers; returns how many fields the line had (at most out.size). */
private fun parseRow(b: ByteArray, a: Int, e: Int, out: DoubleArray): Int {
    var i = a
    var k = 0
    while (k < out.size) {
        val s = i
        var neg = false
        if (i < e && (b[i] == 45.toByte() || b[i] == 43.toByte())) neg = b[i++] == 45.toByte()
        var m = 0L
        var digits = 0
        var frac = -1
        var plain = true
        while (i < e && b[i] != 44.toByte()) {
            val c = b[i].toInt()
            if (c in 48..57) {
                m = m * 10 + (c - 48)
                digits++
                if (frac >= 0) frac++
            } else if (c == 46 && frac < 0) frac = 0
            else if (c != 13) plain = false
            i++
        }
        out[k++] = when {
            digits == 0 -> Double.NaN
            plain && digits <= 18 && m < (1L shl 53) -> {
                val v = if (frac > 0) m / POW10[frac] else m.toDouble()
                if (neg) -v else v
            }
            else -> toDouble(String(b, s, i - s, Charsets.US_ASCII).trim(), Double.NaN)
        }
        if (i >= e) return k
        i++
    }
    return k
}

private fun input(s: Source): InputStream = s.open().let { if (isGz(s.name)) GZIPInputStream(it, 1 shl 16) else it }

private fun readHead(s: Source): RecordHead {
    val h = RecordHead(s)
    val row = DoubleArray(6)
    input(s).use {
        val lines = Lines(it, isGz(s.name))
        var last = Double.NaN
        while (lines.next()) {
            if (lines.b > lines.a && lines.buf[lines.a] == 35.toByte()) {
                val body = lines.text().substring(1).trim()
                when {
                    body.startsWith("saved ") -> h.saved = parseStamp(body.split(' ')[1], "yyyy-MM-dd_HHmmss", false) ?: Double.NaN
                    body.startsWith("t_s = seconds since midnight UTC of ") ->
                        h.midnight = parseStamp(body.substring(body.lastIndexOf(' ') + 1), "yyyy-MM-dd", true) ?: Double.NaN
                    body.startsWith("t_s = seconds since local midnight of ") ->
                        h.midnight = parseStamp(body.substring(body.lastIndexOf(' ') + 1), "yyyy-MM-dd", false) ?: Double.NaN
                    body.startsWith("board_id=") -> BoardNames.parseLine(body)?.let { b -> h.boards[b.first] = b.second }
                    body.contains("sensor=") && h.info.isEmpty() && !body.startsWith("sensor2:") -> h.info = parseKv("# $body")
                }
                continue
            }
            if (parseRow(lines.buf, lines.a, lines.b, row) < 6 || !isNum(row[0]) || !isNum(row[1]) || !isNum(row[5])) continue
            if (h.first.isNaN()) h.first = row[0]
            last = row[0]
            if (!h.midnight.isNaN()) return h
        }
        // Old file: t counts from 0; its last sample was saved at "saved".
        if (h.midnight.isNaN()) h.midnight = (if (h.saved.isNaN()) nowS() else h.saved) - (if (last.isNaN()) 0.0 else last)
    }
    return h
}

/** Appends the samples of a file that are newer than what the store holds. */
private fun readRows(h: RecordHead, shift: Double, st: DataStore, progress: (Long) -> Unit) {
    val size = 8192
    val c = Array(6) { DoubleArray(size) }
    val row = DoubleArray(6)
    var n = 0
    var last = st.last(C_T)
    var humidity = false
    fun flush() {
        st.append(c[0], c[1], c[2], if (humidity) c[3] else null, c[4], c[5], n)
        n = 0
        humidity = false
    }
    input(h.source).use {
        val lines = Lines(it, isGz(h.source.name))
        while (lines.next()) {
            if (lines.b > lines.a && lines.buf[lines.a] == 35.toByte()) continue
            if (parseRow(lines.buf, lines.a, lines.b, row) < 6 || !isNum(row[0]) || !isNum(row[1]) || !isNum(row[5])) continue
            val t = row[0] + shift
            if (t <= last) continue  // the same data twice
            last = t
            c[0][n] = t
            for (k in 1..5) c[k][n] = row[k]
            if (!row[3].isNaN()) humidity = true
            if (++n == size) {
                flush()
                progress(lines.bytes)
            }
        }
        flush()
    }
}

/**
 * Several files of one record (e.g. hourly auto-save files) for both sensors, on the time axis of the earliest file. The
 * sensor 2 and events files next to them are found by themselves. Notes and alarms come from the events files.
 */
fun readRecords(picked: List<Source>, arena: Arena, progress: (String) -> Unit): Record {
    val s1 = ArrayList<Source>()
    val s2 = ArrayList<Source>()
    val ev = LinkedHashMap<String, Pair<Source, Source>>()
    fun add(to: ArrayList<Source>, s: Source) {
        if (to.none { it.id == s.id }) to.add(s)
    }
    for (p in picked) {
        val stem = stripExt(p.name)
        if (stem.endsWith("_events")) continue
        if (stem.endsWith("_sensor2")) {
            add(s2, p)
            continue
        }
        add(s1, p)
        companion(p, "_sensor2", picked)?.let { add(s2, it) }
        companion(p, "_events", picked)?.let { ev[it.id] = Pair(it, p) }
    }
    val h1 = s1.map { readHead(it) }
    val h2 = s2.map { readHead(it) }
    val all = h1 + h2
    if (all.isEmpty()) throw IllegalArgumentException("no data files selected")
    var midnight = Double.MAX_VALUE
    for (h in all) midnight = Math.min(midnight, h.midnight)
    val stores = arrayOf(DataStore(arena), DataStore(arena))
    var no = 0
    try {
        for ((k, heads) in arrayOf(h1, h2).withIndex()) {
            for (h in heads.filter { !it.first.isNaN() }.sortedBy { it.first + it.midnight }) {
                no++
                readRows(h, h.midnight - midnight, stores[k]) {
                    if (arena.full) throw IllegalStateException("not enough free storage for this recording")
                    progress("Opening file $no of ${all.size}: ${grouped(stores[k].n)} samples")
                }
            }
        }
    } catch (e: Throwable) {
        for (s in stores) s.clear()
        throw e
    }
    val boards = LinkedHashMap<String, String>()
    for (h in all) for ((i, n) in h.boards) if (n.isNotEmpty() || !boards.containsKey(i)) boards[i] = n
    val events = ArrayList<Event>()
    for ((file, data) in ev.values) {
        val shift = (h1.firstOrNull { it.source.id == data.id }?.midnight ?: midnight) - midnight
        try {
            for (e in file.open().use { EventFile.read(it) }) {
                if (e.kind == "note" || e.kind == "alarm") events.add(Event(e.kind, e.t + shift, e.text))
            }
        } catch (e: Exception) {
            // an unreadable events file does not keep the data from opening
        }
    }
    return Record(midnight, h1.lastOrNull()?.info ?: emptyMap(), h2.lastOrNull()?.info ?: mapOf("sensor" to "off"), boards,
        all.map { it.source.name }, events, stores[0], stores[1])
}
