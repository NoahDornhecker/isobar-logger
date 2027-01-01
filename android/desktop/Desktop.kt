import com.sun.net.httpserver.HttpServer
import isobarlogger.core.*
import java.io.File
import java.io.FileInputStream
import java.io.FileOutputStream
import java.net.InetSocketAddress
import java.net.URLDecoder
import java.util.concurrent.Executors

// Runs the app's engine and user interface on a computer, for development and for the tests in this folder:
// http://localhost:8123 shows the same pages as the app. A "USB" board is any pair of files or pseudo terminal.

class FileLink(private val path: String) : SerialLink {
    private var input: FileInputStream? = null
    private var output: FileOutputStream? = null
    override fun open() {
        input = FileInputStream(path)
        output = FileOutputStream(path)
    }
    override fun read(b: ByteArray): Int = try {
        input!!.read(b)
    } catch (e: java.io.IOException) {
        -1
    }
    override fun write(b: ByteArray) = output!!.write(b)
    override fun close() {
        input?.close()
        output?.close()
    }
}

class DesktopPlatform(private val home: File, private val usb: String?, private val finders: List<InetSocketAddress>) : Platform, Host {
    override val scratch = File(home, "cache")
    override val prefsFile = File(home, "settings.json")
    override val defaultFolder = File(home, "Documents/Isobar logs")
    override fun folder(path: String): File? = if (path.startsWith("Documents/") || path.startsWith("Download/")) File(home, path) else null
    override fun label(folder: File) = folder.path.removePrefix(home.path + "/")
    override fun usbPorts() = if (usb != null && File(usb).exists()) listOf(UsbPort("usb:test", "XIAO ESP32-C6", "")) else emptyList()
    override fun prepareUsb(port: String, done: (Boolean) -> Unit) = done(true)
    override fun usbLink(port: String): SerialLink = FileLink(usb!!)
    override fun onActive(active: Boolean) = println("active $active")
    override fun onProgress(title: String, text: String) = println("progress $title | $text")
    override fun onAlarm(text: String?, started: Boolean, sound: Boolean) = println("alarm $text started=$started sound=$sound")
    override fun discover() = discoverBoards(null, 600, finders)
    override fun pickFiles() = println("pick")
    override fun share(files: List<File>) = println("share " + files.joinToString { it.name })
    override fun themeChanged(dark: Boolean) = println("dark $dark")
    override fun keepScreenOn(on: Boolean) = println("screen $on")
    override val canShare = true
}

fun query(s: String?): Map<String, String> {
    val m = LinkedHashMap<String, String>()
    for (p in (s ?: "").split('&')) {
        val i = p.indexOf('=')
        if (i > 0) m[p.substring(0, i)] = URLDecoder.decode(p.substring(i + 1), "UTF-8")
    }
    return m
}

fun main(args: Array<String>) {
    val opt = args.filter { it.contains('=') }.associate { Pair(it.substringBefore('='), it.substringAfter('=')) }
    val port = (opt["port"] ?: "8123").toInt()
    val www = File(opt["www"] ?: "app/src/main/assets/www")
    val finders = (opt["finders"] ?: "").split(',').filter { it.isNotEmpty() }.map { InetSocketAddress(it.substringBefore(':'), it.substringAfter(':').toInt()) }
    val platform = DesktopPlatform(File(opt["home"] ?: "build/desktop-home"), opt["usb"], finders)
    val engine = Engine(platform)
    val api = Api(engine, platform, platform)
    val server = HttpServer.create(InetSocketAddress("127.0.0.1", port), 0)
    server.executor = Executors.newFixedThreadPool(4)
    server.createContext("/") { x ->
        val path = x.requestURI.path
        val q = query(x.requestURI.rawQuery)
        val r = if (path == "/test/open") {  // files from anywhere, like the system's file picker
            engine.open(q["files"]!!.split('|').map { DiskSource(File(it)) })
            Reply("text/plain", ByteArray(0))
        } else if (path == "/test/idle") {
            engine.idle()
            Reply("text/plain", ByteArray(0))
        } else if (path.startsWith("/api/")) api.handle(path, q) else {
            val f = File(www, if (path == "/") "index.html" else path.substring(1))
            if (f.isFile) Reply(when (f.extension) { "html" -> "text/html"; "css" -> "text/css"; "js" -> "text/javascript"; "ttf" -> "font/ttf"; else -> "application/octet-stream" }, f.readBytes()) else null
        }
        x.responseHeaders.add("Cache-Control", "no-store")
        if (r == null) x.sendResponseHeaders(404, -1) else {
            x.responseHeaders.add("Content-Type", r.mime)
            x.sendResponseHeaders(200, if (r.bytes.isEmpty()) -1 else r.bytes.size.toLong())
            if (r.bytes.isNotEmpty()) x.responseBody.write(r.bytes)
        }
        x.close()
    }
    server.start()
    println("http://localhost:$port")
}
