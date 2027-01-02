import isobarlogger.core.*
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.util.Random

// Auto-save on a storage that fails at random: full in the middle of a line, or removed and back after a while. In the
// end every sample has to be in the files once, under the settings it was recorded with, and every note once. Only a file
// that was open when the storage was removed may end in a torn line (the reader skips it) and hold samples that are in a
// later file as well (the reader drops those).
//
//   java -cp core.jar:desktop.jar:kotlin-stdlib.jar FaultsKt [first seed] [number of seeds]

private object Storage {
    var space = Long.MAX_VALUE
    var gone = false
    private val open = HashSet<Faulty>()
    val cutOff = HashSet<String>()

    class Faulty(file: File) : FileOutputStream(file) {
        private val file = file
        var dead = false
        override fun write(b: ByteArray) = write(b, 0, b.size)
        override fun write(b: ByteArray, off: Int, len: Int) = synchronized(Storage) {
            if (gone || dead) throw IOException("storage removed")
            val k = Math.min(len.toLong(), space).toInt()
            super.write(b, off, k)
            space -= k
            if (k < len) throw IOException("No space left on device")
        }
        override fun close() {
            synchronized(Storage) { open.remove(this) }
            super.close()
        }
        // closed below the writer: cutting and syncing it fails, too
        fun remove() {
            dead = true
            cutOff.add(file.name)
            super.close()
        }
    }

    @Synchronized
    fun create(f: File): FileOutputStream {
        if (gone) throw IOException("storage removed")
        return Faulty(f).also { open.add(it) }
    }

    @Synchronized
    fun remove() {
        gone = true
        for (f in open.toList()) f.remove()
    }

    @Synchronized
    fun repair() {
        gone = false
        space = Long.MAX_VALUE
    }

    @Synchronized
    fun fill(left: Long) {
        space = left
    }
}

private fun check(ok: Boolean, what: String) {
    if (!ok) throw IllegalStateException(what)
}

private fun round(seed: Long, dir: File): String {
    dir.deleteRecursively()
    Storage.cutOff.clear()
    val rnd = Random(seed)
    val saver = AutoSaver({ dir }, { null })
    saver.configure(mapOf("compress" to rnd.nextBoolean(), "every_h" to 24))
    val arena = Arena(null)
    val stores = arrayOf(DataStore(arena), DataStore(arena))
    val made = intArrayOf(0, 0)
    val info = Array<Map<String, String>>(2) { linkedMapOf("sensor" to "BMP581", "ok" to "1", "conv_ms" to "0") }
    val settings = Array(2) { ArrayList<String>() }
    var notes = 0
    var failures = 0
    fun write() = saver.write(stores, info, 1797984000.0, true)
    for (step in 0 until 60) {
        val x = rnd.nextDouble()
        when {
            x < 0.12 -> Storage.fill(rnd.nextInt(300_000).toLong())
            x < 0.2 -> Storage.remove()
            x < 0.4 -> Storage.repair()
            x < 0.47 -> {
                write()  // as the engine does before new settings
                val i = rnd.nextInt(2)
                info[i] = LinkedHashMap(info[i]).also { it["conv_ms"] = "${rnd.nextInt(9)}" }
            }
            x < 0.55 -> saver.rotate()
            x < 0.7 -> for (i in 0..1) saver.shift(i + 1, stores[i].dropFront(saver.synced(i + 1)))
            x < 0.8 -> saver.addEvent(Event("note", 1000.0, "${notes++}"), 1797984000.0)
        }
        for (i in 0..1) {
            val m = rnd.nextInt(4000)
            val a = made[i]
            fun col(f: (Int) -> Double) = DoubleArray(m) { f(a + it) }
            stores[i].append(col { 1000 + it / 493.0 }, col { 101325.0 }, col { 22.0 }, null, col { 2.03 }, col { it.toDouble() }, m)
            made[i] += m
            for (q in 0 until m) settings[i].add(info[i]["conv_ms"]!!)
        }
        write()
        if (rnd.nextBoolean()) saver.drain(20_000)
        if (saver.stuck) failures++
    }
    Storage.repair()
    for (k in 0 until 300) {
        write()
        check(saver.drain(20_000), "the writer hangs")
        if (saver.missing() == Pair(0, 0) && saver.error == null) break
    }
    check(saver.status().second && (1..2).all { saver.written(it) == stores[it - 1].n }, "not everything is saved: ${saver.status()} ${saver.missing()}")
    saver.rotate()
    saver.drain(20_000)
    val files = dir.listFiles()!!
    for (i in 0..1) {
        val seen = IntArray(made[i])
        val again = BooleanArray(made[i])
        for (f in files.filter { !it.name.contains("_events") && it.name.contains("_sensor2") == (i == 1) }) {
            check(!f.name.endsWith(".part"), "left over: ${f.name}")
            val cut = f.name.removeSuffix(".gz") in Storage.cutOff
            var text = (if (f.name.endsWith(".gz")) java.util.zip.GZIPInputStream(f.inputStream()) else f.inputStream()).use { it.readBytes() }.toString(Charsets.UTF_8)
            check(cut || text.endsWith("\n"), "torn last line in ${f.name}")
            text = text.substringBeforeLast('\n')
            val (head, rows) = text.split('\n').filter { it.isNotEmpty() }.partition { it.startsWith("#") }
            if (cut && rows.isEmpty()) continue
            val conv = head.first { it.contains("conv_ms=") }.substringAfter("conv_ms=").substringBefore(' ')
            check(rows.isNotEmpty(), "empty file ${f.name}")
            for (r in rows) {
                check(r.count { it == ',' } == 5, "torn line in ${f.name}: $r")
                val s = r.substringAfterLast(',').toInt()
                if (cut) again[s] = true else seen[s]++
                check(settings[i][s] == conv, "sample $s under the wrong settings in ${f.name}")
            }
        }
        val missing = seen.indices.count { seen[it] == 0 && !again[it] }
        check(missing == 0 && seen.all { it <= 1 }, "sensor ${i + 1}: $missing samples missing, ${seen.count { it > 1 }} twice")
    }
    val found = files.filter { it.name.endsWith("_events.csv") }.flatMap { f -> f.inputStream().use { EventFile.read(it) } }.map { it.text.toInt() }.sorted().distinct()
    check(found == (0 until notes).toList(), "notes: $found of $notes")
    for (s in stores) s.clear()
    return "${made[0]} + ${made[1]} samples, $notes notes, ${files.size} files, $failures times out of order"
}

fun main(args: Array<String>) {
    createOutput = { Storage.create(it) }
    val first = args.getOrNull(0)?.toLong() ?: 0
    val dir = File(System.getProperty("java.io.tmpdir"), "isobar-faults-$first")
    var bad = 0
    for (seed in first until first + (args.getOrNull(1)?.toLong() ?: 20)) try {
        val r = round(seed, dir)
        if (seed < first + 3) println("ok   seed $seed: $r")
    } catch (e: Exception) {
        bad++
        println("FAIL seed $seed: ${e.message}")
    }
    dir.deleteRecursively()
    println(if (bad == 0) "ALL OK" else "$bad FAILED")
    System.exit(if (bad == 0) 0 else 1)
}
