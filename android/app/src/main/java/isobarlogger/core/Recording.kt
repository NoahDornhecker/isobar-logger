package isobarlogger.core

import java.io.File
import java.io.FileInputStream
import java.io.FileOutputStream
import java.io.IOException
import java.io.OutputStream
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicIntegerArray
import java.util.concurrent.atomic.AtomicReferenceArray
import java.util.zip.GZIPOutputStream

// Crash-safe recording: every sample goes to a file while it is recorded (port of gui/recording.py).
//
// The engine hands the new rows over about once a second; a worker thread appends them to CSV files (one per sensor) and
// flushes them. A new file starts every hour, 6 hours or day (aligned to UTC, like the time axis), when the sensor
// settings or the board change (the header describes them), when the data is cleared, and after a write error (storage full,
// card removed). The samples stay in memory until they are in the storage, so the new file starts with everything that is
// missing. Finished files can be compressed; the one being written is always plain CSV, so it is readable after a crash.

fun defaultRecording(): LinkedHashMap<String, Any?> = obj(
    "enabled" to true,
    "folder" to "",  // empty: the platform's default
    "every_h" to 1,
    "compress" to true,
    "keep_h" to 6  // samples kept in memory: 0 = all, else the last keep_h hours
)

/** path -> path.gz; the plain file goes once the copy is complete and in the storage. */
fun compressFile(f: File): File {
    val tmp = File(f.path + ".gz.part")
    val gz = File(f.path + ".gz")
    try {
        FileInputStream(f).use { src ->
            FileOutputStream(tmp).use { out ->
                val dst = GZIPOutputStream(out, 1 shl 16)
                val b = ByteArray(1 shl 16)
                while (true) {
                    val k = src.read(b)
                    if (k < 0) break
                    dst.write(b, 0, k)
                }
                dst.finish()
                out.fd.sync()  // else a flat battery could take both: the copy may be in the system's cache only
                dst.close()
            }
        }
        if (!tmp.renameTo(gz)) throw IOException("cannot rename ${tmp.name}")
    } catch (e: Exception) {  // storage full: the part would take the space that the next rows need
        tmp.delete()
        throw e
    }
    if (!f.delete()) throw IOException("${gz.name} is complete, but ${f.name} cannot be deleted")
    return gz
}

private const val PIECE = 1 shl 15  // samples per job for the writer
private const val IN_FLIGHT = 8 * PIECE  // samples per sensor that wait for the writer at most (48 bytes each)
private const val RETRY_S = 5.0  // after a failed write: try again this often, with new files
private const val EVENTS = 0  // the events file, next to sensors 1 and 2
/** Opens a file of the auto-save; desktop/Faults.kt puts a failing one in its place. */
var createOutput: (File) -> FileOutputStream = { FileOutputStream(it) }
private val ENDINGS = arrayOf("_events.csv", ".csv", "_sensor2.csv")

/**
 * An unbroken sequence of writes. After an error everything behind it in the queue is skipped, so that no hole can
 * appear, and the AutoSaver starts a new run at the last confirmed position.
 *
 * Positions count the samples since the last reset(), not store indices: the stores are renumbered (memory limit) while
 * jobs are in the queue. Channel 0 (EVENTS) counts the entries of the events file.
 */
private class Run(start: IntArray, @Volatile var error: String?) {
    val done = AtomicIntegerArray(start)  // written up to here
    val synced = AtomicIntegerArray(start)  // certainly in the storage, no matter what happens: may be forgotten
    @Volatile
    var failedAt = 0.0
    @Volatile
    var failed = false

    fun position() = IntArray(3) { done[it] }
}

/** Samples recorded with the same board and settings: one file header describes them all. */
private class Stretch(val key: String, val infos: Array<Map<String, String>>, val midnight: Double, val board: Pair<String, String>, val start: IntArray) {
    val sensor = if (infos[0]["ok"] == "1") infos[0]["sensor"] ?: "BMP" else "BMP"
    var end: IntArray? = null  // null: still going on
}

private class OpenFile(val file: File, val start: Int) {
    val out = createOutput(file)
    @Volatile
    var good = 0L  // length written completely
    private var synced = 0L
    var pos = start
    var syncedPos = start

    fun write(p: Int, body: (OutputStream) -> Unit) {
        body(out)
        good = out.channel.position()
        pos = p
    }

    fun sync() {
        if (synced == good) return
        out.fd.sync()
        synced = good
        syncedPos = pos
    }

    fun cut() {
        out.channel.truncate(good)
    }

    fun cutToSynced() {
        out.channel.truncate(synced)
    }
}

/** The files of one stretch and period. The writer claims the name and opens the files when there is something to write. */
private class FileSet(val run: Run, val stretch: Stretch, val period: Long, val dir: File) {
    private val stamp = fileStamp()
    val base = "${stamp}_${stretch.sensor}${BoardNames.fileTag(stretch.board.second)}"
    @Volatile
    var stem: String? = null
    val files = AtomicReferenceArray<OpenFile?>(3)

    fun header(ch: Int): String {
        if (ch == EVENTS) return EventFile.HEADER
        val lines = arrayListOf("saved $stamp", kvLine(stretch.infos[ch - 1]))
        if (ch == 2) lines.add("sensor 2")
        if (stretch.board.first.isNotEmpty()) lines.add(BoardNames.headerLine(stretch.board.first, stretch.board.second))
        lines.add(timeLine(stretch.midnight))
        lines.add(CSV_COLUMNS)
        return headerText(lines)
    }
}

/** Appends rows to files; opens, closes and compresses them. All file access happens in this thread. */
private class FileWriter : Thread("autosave") {
    private class Job(val run: Run?, val work: () -> Unit)

    private val jobs = LinkedBlockingQueue<Job>()
    private var open: FileSet? = null
    private var syncAt = 0L  // nanoTime, 0: everything is in the storage
    /** The last finished file that had to stay plain, and why. */
    @Volatile
    var notCompressed: String? = null
        private set

    init {
        isDaemon = true
        start()
    }

    override fun run() {
        while (true) {
            val wait = syncAt - System.nanoTime()
            val job = if (syncAt == 0L) jobs.take() else if (wait > 0) jobs.poll(wait, TimeUnit.NANOSECONDS) else null
            try {
                if (job == null) open?.let { sync(it) } ?: run { syncAt = 0 }
                else if (job.run == null || !job.run.failed) job.work()
            } catch (e: Exception) {  // shown in the app; the recording in memory goes on
                (job?.run ?: open?.run)?.let { fail(it, e) }
            }
        }
    }

    private fun sync(s: FileSet) {
        for (ch in 0..2) s.files[ch]?.let {
            it.sync()
            s.run.synced[ch] = it.syncedPos
        }
        syncAt = 0
    }

    private fun quietly(job: () -> Unit) {
        try {
            job()
        } catch (e: Exception) {
        }
    }

    /** Gives up the open files, at their last complete line, and ends the run. */
    private fun fail(run: Run, e: Exception) {
        val s = open
        open = null
        syncAt = 0
        if (s != null) for (ch in 0..2) {
            val f = s.files[ch] ?: continue
            try {
                f.cut()
                f.sync()
                run.synced[ch] = f.syncedPos
            } catch (x: Exception) {  // what was not synced may be lost (card removed): write it again
                run.done[ch] = Math.min(run.done[ch], f.syncedPos)
                quietly { f.cutToSynced() }
            }
            quietly { f.out.close() }
            if (run.done[ch] == f.start) quietly { f.file.delete() }  // nothing in it counts: would pile up with every attempt
        }
        run.error = e.message ?: e.javaClass.simpleName
        run.failedAt = monoS()
        run.failed = true  // last: now the AutoSaver looks at the rest
    }

    /** Creates a file of the set. The first one claims the name: base, or base-2, base-3, ... if it is in use. */
    private fun claim(s: FileSet, ending: String): File {
        s.stem?.let {
            val f = File(s.dir, it + ending)
            if (!f.createNewFile()) throw IOException("${f.name} exists already")
            return f
        }
        s.dir.mkdirs()
        if (!s.dir.isDirectory) throw IOException("the folder ${s.dir.name} cannot be created")
        for (i in 1..99) {
            val stem = if (i == 1) s.base else "${s.base}-$i"
            if (ENDINGS.any { File(s.dir, stem + it).exists() || File(s.dir, "$stem$it.gz").exists() }) continue
            val f = File(s.dir, stem + ending)
            try {
                if (!f.createNewFile()) continue
            } catch (e: IOException) {
                // the folder cannot be written, or the name is taken by a file of another app that this one may not see
                if (!s.dir.canWrite()) throw e
                if (i == 99) throw e
                continue
            }
            s.stem = stem
            return f
        }
        throw IOException("no free file name like ${s.base}")
    }

    private fun append(s: FileSet, ch: Int, pos: Int, body: (OutputStream) -> Unit) {
        var f = s.files[ch]
        if (f == null) {
            val file = claim(s, ENDINGS[ch])
            open = s
            f = try {
                OpenFile(file, s.run.done[ch])
            } catch (e: IOException) {
                quietly { file.delete() }  // claimed, but empty
                throw e
            }
            s.files[ch] = f
            f.write(f.start) { it.write(s.header(ch).toByteArray(Charsets.UTF_8)) }
        }
        f.write(pos, body)
        s.run.done[ch] = pos
        if (syncAt == 0L) syncAt = Math.max(1, System.nanoTime() + FSYNC_NS)
    }

    fun rows(s: FileSet, ch: Int, cols: Array<DoubleArray>, pos: Int) = jobs.put(Job(s.run) {
        append(s, ch, pos) { out ->
            val b = RowBuffer(out)
            for (i in cols[0].indices) b.row(cols, i)
            b.flush()
        }
        s.run.error = null
    })

    fun events(s: FileSet, text: String, pos: Int) = jobs.put(Job(s.run) {
        append(s, EVENTS, pos) { it.write(text.toByteArray(Charsets.UTF_8)) }
    })

    fun finish(s: FileSet, compress: Boolean) = jobs.put(Job(s.run) {
        sync(s)
        open = null
        val files = (0..2).map { s.files.getAndSet(it, null) }
        for (f in files) f?.out?.close()
        if (compress) for (f in files.drop(1)) if (f != null) try {
            compressFile(f.file)
            notCompressed = null
        } catch (e: Exception) {  // nothing is lost: the plain file stays
            notCompressed = "${f.file.name} (${e.message ?: e.javaClass.simpleName})"
        }
    })

    /** Waits until everything handed over so far has been processed. */
    fun drain(ms: Long): Boolean {
        val done = java.util.concurrent.CountDownLatch(1)
        jobs.put(Job(null) { done.countDown() })
        return done.await(ms, TimeUnit.MILLISECONDS)
    }

    companion object {
        // A crash of the app costs nothing that was written. Only a phone that switches off at once (battery taken out)
        // can lose up to this; syncing every second as on the computer would keep the storage awake and cost battery.
        private const val FSYNC_NS = 10_000_000_000L
    }
}

/**
 * Writes the samples of both stores to rolling files. A sample counts as written when the writer has confirmed it, not
 * when it was handed over. After an error the files are given up and everything that is not confirmed goes to new ones,
 * from the stores: samples must not leave the memory beyond `synced`.
 */
class AutoSaver(private val defaultFolder: () -> File, private val resolve: (String) -> File?) {
    private class Waiting(val no: Int, val event: Event, val midnight: Double)

    var cfg: Map<String, Any?> = defaultRecording()
        private set
    var board = Pair("", "")  // ID and name of the board the samples come from
    private var run = Run(intArrayOf(0, 0, 0), null)
    private var handed = run.position()  // positions handed to the writer
    private val dropped = intArrayOf(0, 0, 0)  // samples the stores have dropped since reset(): position - store index
    private var seen = intArrayOf(0, 0, 0)  // positions of the stores' ends at the last write()
    private val stretches = ArrayList<Stretch>()  // with unconfirmed samples, and the one going on
    private var files: FileSet? = null
    private var waiting = ArrayList<Waiting>()  // events that are not confirmed
    private var eventNo = 0
    private val writer = FileWriter()

    val enabled get() = cfg.bool("enabled", true)
    val folder: File get() = cfg.str("folder", "").let { if (it.isEmpty()) defaultFolder() else resolve(it) ?: defaultFolder() }

    fun configure(c: Map<String, Any?>) {
        val new = LinkedHashMap(defaultRecording())
        new.putAll(c)
        val restart = listOf("enabled", "folder", "every_h").any { new[it].toString() != cfg[it].toString() }
        if (enabled && !new.bool("enabled", true)) stretches.lastOrNull()?.let { if (it.end == null) it.end = seen.copyOf() }
        cfg = new
        if (restart) {
            rotate()
            run.failedAt = Double.NEGATIVE_INFINITY  // another folder: try it now
        }
    }

    /** Finishes the current files; the next rows start new ones. */
    fun rotate() {
        files?.let { writer.finish(it, cfg.bool("compress", true)) }
        files = null
    }

    /** New data in the stores (cleared or opened): nothing of it is to be saved. */
    fun reset(n1: Int = 0, n2: Int = 0) {
        rotate()
        run = Run(intArrayOf(eventNo, n1, n2), run.error)
        handed = run.position()
        dropped.fill(0)
        seen = intArrayOf(0, n1, n2)
        stretches.clear()
        waiting = ArrayList()
    }

    /** Leaves out what came while saving was off. Samples of an earlier outage are still to be saved. */
    fun skip(n1: Int, n2: Int) {
        seen = intArrayOf(0, n1 + dropped[1], n2 + dropped[2])
    }

    fun shift(ch: Int, k: Int) {
        dropped[ch] += k
    }

    /** How many samples of store `ch` are in files (or need no saving), counted from the front: the first missing one ends it. */
    fun written(ch: Int): Int = Math.max(firstMissing(ch, run.done[ch]) - dropped[ch], 0)

    /** The same, but certainly in the storage: up to here samples can leave the memory. */
    fun synced(ch: Int): Int = Math.max(firstMissing(ch, run.synced[ch]) - dropped[ch], 0)

    private fun firstMissing(ch: Int, done: Int): Int {
        for (s in stretches) {
            val a = Math.max(done, s.start[ch])
            val end = s.end
            if (end == null || a < end[ch]) return a
        }
        return Math.max(done, seen[ch])
    }

    /** Samples (as of the last write()) and events that are not in files yet. */
    fun missing(): Pair<Int, Int> {
        if (!enabled) return Pair(0, 0)
        var n = 0
        for (s in stretches) for (ch in 1..2)
            n += Math.max((s.end ?: seen)[ch] - Math.max(Math.max(run.done[ch], s.start[ch]), dropped[ch]), 0)
        return Pair(n, waiting.count { it.no > run.done[EVENTS] })
    }

    /** Hands the rows recorded since the last call to the writer. `now`: after an error, try again at once. */
    fun write(stores: Array<DataStore>, infos: Array<Map<String, String>>, midnight: Double?, now: Boolean = false) {
        if (!enabled || midnight == null) return
        val end = intArrayOf(0, stores[0].n + dropped[1], stores[1].n + dropped[2])
        describe(infos, midnight)
        seen = end
        var room = IN_FLIGHT
        if (run.failed) {
            if (!now && monoS() - run.failedAt < RETRY_S) return
            run = Run(run.position(), run.error)  // all of it is synced, see FileWriter.fail()
            handed = run.position()
            files = null
            room = PIECE  // see first whether it works again
        }
        while (stretches.isNotEmpty() && stretches[0].end.let { e -> e != null && (1..2).all { run.synced[it] >= e[it] } }) stretches.removeAt(0)
        val period = (nowS() / (3600 * Math.max(cfg.num("every_h", 1.0), 0.01))).toLong()
        if (files != null && files!!.period != period) rotate()
        handRows(stores, period, room)
        handEvents(period)
        if (run.error != null && !run.failed && missing() == Pair(0, 0)) run.error = null
    }

    /** Starts a new stretch when the board or the settings have changed since the last call. */
    private fun describe(infos: Array<Map<String, String>>, midnight: Double) {
        val key = "$board|$midnight|${infos[0]}|${infos[1]}"
        val last = stretches.lastOrNull()
        if (last != null && last.end == null) {
            if (last.key == key) return
            last.end = seen.copyOf()
        }
        stretches.add(Stretch(key, infos.copyOf(), midnight, board, seen.copyOf()))
    }

    private fun filesFor(s: Stretch, period: Long): FileSet {
        files?.let { if (it.stretch === s) return it }
        rotate()
        return FileSet(run, s, period, folder).also { files = it }
    }

    private fun handRows(stores: Array<DataStore>, period: Long, room: Int) {
        for (s in stretches) for (ch in 1..2) {
            val end = (s.end ?: seen)[ch]
            val from = Math.max(s.start[ch], dropped[ch])
            var a = Math.max(handed[ch], from)
            val limit = Math.min(end, Math.max(run.done[ch], from) + room)
            while (a < limit) {
                val b = Math.min(a + PIECE, limit)
                val st = stores[ch - 1]
                writer.rows(filesFor(s, period), ch, Array(FILE_COLS.size) { st.slice(FILE_COLS[it], a - dropped[ch], b - dropped[ch]) }, b)
                handed[ch] = b
                a = b
            }
            if (a < end) return  // the writer is busy with a lot already; the rest comes with the next calls
        }
    }

    /** Appends an event to <current file>_events.csv. */
    fun addEvent(e: Event, midnight: Double?) {
        if (!enabled || midnight == null) return
        waiting.add(Waiting(++eventNo, e, midnight))
        files?.let { handEvents(it.period) }  // else with the next write(), which starts the files
    }

    private fun handEvents(period: Long) {
        waiting = ArrayList(waiting.filter { it.no > run.synced[EVENTS] })
        val new = waiting.filter { it.no > handed[EVENTS] }
        if (new.isEmpty() || run.failed || stretches.isEmpty()) return
        val f = files ?: filesFor(stretches.last(), period)
        // the times in a file count from the midnight of that file
        val text = new.joinToString("") { EventFile.row(it.event, f.stretch.midnight, it.midnight - f.stretch.midnight) }
        handed[EVENTS] = new.last().no
        writer.events(f, text, new.last().no)
    }

    /** Why writing fails (null: it works), until rows are written again. */
    val error: String? get() = if (enabled) run.error else null
    /** The last attempt has failed, and the next one has not begun. */
    val stuck: Boolean get() = run.failed
    /** The file of a sensor that is being written now. */
    fun path(ch: Int): File? = files?.files?.get(ch)?.file

    fun status(): Pair<String, Boolean> {
        if (!enabled) return Pair("Off. Use “Save CSV” to keep the data.", true)
        error?.let { return Pair("Writing failed: $it", false) }
        val plain = writer.notCompressed?.let { " Not compressed: $it." } ?: ""
        val p = path(1) ?: path(2) ?: return Pair("Waiting for data. Files go to ${folder.name}.$plain", true)
        val mb = (1..2).map { files?.files?.get(it)?.good ?: 0L }.sum() / 1e6
        return Pair("Writing ${p.name} (${fix(mb, 1)} MB) in ${p.parentFile?.name}.$plain", true)
    }

    fun drain(ms: Long): Boolean = writer.drain(ms)
}
