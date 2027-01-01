package isobarlogger.core

import java.io.File
import java.io.FileInputStream
import java.io.FileOutputStream
import java.io.IOException
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import java.util.zip.GZIPOutputStream

// Crash-safe recording: every sample goes to a file while it is recorded (port of gui/recording.py).
//
// The engine hands the new rows over about once a second; a worker thread appends them to CSV files (one per sensor) and
// flushes them. A new file starts every hour, 6 hours or day (aligned to UTC, like the time axis), when the sensor
// settings or the board change (the header describes them), and when the data is cleared. Finished files can be
// compressed; the one being written is always plain CSV, so it is readable after a crash.

fun defaultRecording(): LinkedHashMap<String, Any?> = obj(
    "enabled" to true,
    "folder" to "",  // empty: the platform's default
    "every_h" to 1,
    "compress" to true,
    "keep_h" to 6  // samples kept in memory: 0 = all, else the last keep_h hours
)

/** path -> path.gz; the plain file goes once the copy is complete. */
fun compressFile(f: File): File {
    val tmp = File(f.path + ".gz.part")
    FileInputStream(f).use { src ->
        GZIPOutputStream(FileOutputStream(tmp), 1 shl 16).use { dst ->
            val b = ByteArray(1 shl 16)
            while (true) {
                val k = src.read(b)
                if (k < 0) break
                dst.write(b, 0, k)
            }
        }
    }
    val gz = File(f.path + ".gz")
    if (!tmp.renameTo(gz)) throw IOException("cannot rename ${tmp.name}")
    f.delete()
    return gz
}

/** Appends rows to files; opens, closes and compresses them. All file access happens in this thread. */
private class FileWriter : Thread("autosave") {
    class OpenFile(val file: File) {
        val out = FileOutputStream(file, true)
        val rows = RowBuffer(out)
    }

    private val jobs = LinkedBlockingQueue<() -> Unit>()
    private val files = HashMap<String, OpenFile>()
    private var lastSync = System.nanoTime()
    @Volatile
    var error: String? = null
    private val sizes = java.util.concurrent.ConcurrentHashMap<String, Long>()

    init {
        isDaemon = true
        start()
    }

    fun size(f: File?): Long = if (f == null) 0 else sizes[f.path] ?: 0
    fun add(job: () -> Unit) {
        jobs.put(job)
    }

    override fun run() {
        while (true) {
            val job = jobs.take()
            try {
                job()
                error = null
            } catch (e: Exception) {  // shown in the app; the recording in memory goes on
                error = e.message ?: e.javaClass.simpleName
            }
            if (System.nanoTime() - lastSync > 10_000_000_000L) {
                lastSync = System.nanoTime()
                for (f in files.values) try {
                    f.out.fd.sync()
                } catch (e: IOException) {
                }
            }
        }
    }

    fun open(f: File, header: String) = add {
        f.parentFile?.mkdirs()
        val o = OpenFile(f)
        o.out.write(header.toByteArray(Charsets.UTF_8))
        files[f.path] = o
        sizes[f.path] = f.length()
    }

    fun rows(f: File, cols: Array<DoubleArray>) = add {
        val o = files[f.path] ?: throw IOException("${f.name} could not be opened")
        for (i in cols[0].indices) o.rows.row(cols, i)
        o.rows.flush()
        sizes[f.path] = f.length()
    }

    fun append(f: File, header: String, text: String) = add {
        f.parentFile?.mkdirs()
        FileOutputStream(f, true).use {
            if (f.length() == 0L) it.write(header.toByteArray(Charsets.UTF_8))
            it.write(text.toByteArray(Charsets.UTF_8))
        }
    }

    fun finish(f: File, compress: Boolean) = add {
        val o = files.remove(f.path)
        sizes.remove(f.path)
        if (o != null) {
            o.out.fd.sync()
            o.out.close()
            if (compress) compressFile(f)
        }
    }

    /** Waits until everything handed over so far is written. */
    fun drain(seconds: Long): Boolean {
        val done = java.util.concurrent.CountDownLatch(1)
        add { done.countDown() }
        return done.await(seconds, TimeUnit.SECONDS)
    }
}

class AutoSaver(private val defaultFolder: () -> File, private val resolve: (String) -> File?) {
    var cfg: Map<String, Any?> = defaultRecording()
        private set
    /** Samples of each store that are in files (or came from one). */
    val written = intArrayOf(0, 0, 0)
    val paths = arrayOfNulls<File>(3)
    var board = Pair("", "")  // ID and name of the board the samples come from
    private var stem: File? = null
    private var period = 0L
    private var infoKey = ""
    private var sensor = "BMP"
    private val writer = FileWriter()

    val enabled get() = cfg.bool("enabled", true)
    val folder: File get() = cfg.str("folder", "").let { if (it.isEmpty()) defaultFolder() else resolve(it) ?: defaultFolder() }

    fun configure(c: Map<String, Any?>) {
        val new = LinkedHashMap(defaultRecording())
        new.putAll(c)
        val restart = listOf("enabled", "folder", "every_h").any { new[it].toString() != cfg[it].toString() }
        cfg = new
        if (restart) rotate()
    }

    /** Finishes the current files; the next rows start new ones. */
    fun rotate() {
        for (ch in 1..2) {
            paths[ch]?.let { writer.finish(it, cfg.bool("compress", true)) }
            paths[ch] = null
        }
        stem = null
    }

    /** New data in the stores (cleared or opened): nothing of it is to be saved. */
    fun reset(n1: Int = 0, n2: Int = 0) {
        rotate()
        written[1] = n1
        written[2] = n2
    }

    fun shift(ch: Int, k: Int) {
        written[ch] = Math.max(written[ch] - k, 0)
    }

    /** The name of the current files without its ending. `claim`: ending of the file that is about to be written. */
    private fun ensureStem(claim: String): File {
        stem?.let { return it }
        val base = "${fileStamp()}_$sensor${BoardNames.fileTag(board.second)}"
        val dir = folder
        // base, or base-2, base-3, ... if it is in use. Creating the file claims the name.
        for (i in 1..99) {
            val s = if (i == 1) base else "$base-$i"
            try {
                dir.mkdirs()
                if (listOf(".csv", ".csv.gz").any { File(dir, s + it).exists() } || !File(dir, s + claim).createNewFile()) continue
            } catch (e: IOException) {
                // the folder cannot be written (the writer runs into it, too, and reports it), or the name is taken by a
                // file of another app that this one may not see
                if (!dir.canWrite()) break
                continue
            }
            return File(dir, s).also { stem = it }
        }
        return File(dir, base).also { stem = it }
    }

    /** Hands the rows recorded since the last call to the writer. */
    fun write(stores: Array<DataStore>, infos: Array<Map<String, String>>, midnight: Double?) {
        if (!enabled || midnight == null) return
        val p = (nowS() / (3600 * Math.max(cfg.num("every_h", 1.0), 0.01))).toLong()
        val key = "$board|${infos[0]}|${infos[1]}"
        if (stem != null && (p != period || key != infoKey)) rotate()
        period = p
        infoKey = key
        sensor = if (infos[0]["ok"] == "1") infos[0]["sensor"] ?: "BMP" else "BMP"
        for (ch in 1..2) {
            val st = stores[ch - 1]
            val a = written[ch]
            if (st.n <= a) continue
            var path = paths[ch]
            if (path == null) {
                val ending = if (ch == 1) ".csv" else "_sensor2.csv"
                val s = ensureStem(ending)
                path = File(s.path + ending)
                paths[ch] = path
                val lines = ArrayList<String>()
                lines.add("saved ${s.name.substring(0, 17)}")
                lines.add(kvLine(infos[ch - 1]))
                if (ch == 2) lines.add("sensor 2")
                if (board.first.isNotEmpty()) lines.add(BoardNames.headerLine(board.first, board.second))
                lines.add(timeLine(midnight))
                lines.add(CSV_COLUMNS)
                writer.open(path, headerText(lines))
            }
            writer.rows(path, Array(FILE_COLS.size) { st.slice(FILE_COLS[it], a, st.n) })
            written[ch] = st.n
        }
    }

    /** Appends an event to <current file>_events.csv. */
    fun addEvent(e: Event, midnight: Double?) {
        if (!enabled) return
        writer.append(File(ensureStem("_events.csv").path + "_events.csv"), EventFile.HEADER, EventFile.row(e, midnight))
    }

    val error: String? get() = writer.error

    fun status(): Pair<String, Boolean> {
        if (!enabled) return Pair("Off. Use “Save CSV” to keep the data.", true)
        writer.error?.let { return Pair("Writing failed: $it", false) }
        val p = paths[1] ?: paths[2] ?: return Pair("Waiting for data. Files go to ${folder.name}.", true)
        val mb = (writer.size(paths[1]) + writer.size(paths[2])) / 1e6
        return Pair("Writing ${p.name} (${fix(mb, 1)} MB) in ${p.parentFile?.name}.", true)
    }

    fun drain(seconds: Long): Boolean = writer.drain(seconds)
}
