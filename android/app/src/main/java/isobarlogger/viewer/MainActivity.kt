package isobarlogger.viewer

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.content.ActivityNotFoundException
import android.content.ClipData
import android.content.Intent
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.OpenableColumns
import android.view.WindowManager
import android.webkit.RenderProcessGoneDetail
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebView
import android.webkit.WebViewClient
import isobarlogger.core.Reply
import isobarlogger.core.Source
import java.io.ByteArrayInputStream
import java.io.File
import java.io.FileNotFoundException
import java.io.IOException
import java.io.InputStream

/**
 * The screen: a WebView with the pages in assets/www. They ask the engine for data under https://appassets.androidplatform.net;
 * these requests are answered here and never leave the phone, and all others are refused.
 */
class MainActivity : Activity() {
    private val app get() = application as LoggerApp
    private var web: WebView? = null

    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        showBars(app.engine.ui("theme") != "light")
        createWeb()
        if (Build.VERSION.SDK_INT <= 29 && !app.platform.mayWrite) requestPermissions(arrayOf(Manifest.permission.WRITE_EXTERNAL_STORAGE), 1)
        if (state == null) handle(intent)
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun createWeb() {
        val w = WebView(this)
        w.setBackgroundColor(Color.TRANSPARENT)
        w.isVerticalScrollBarEnabled = false
        w.settings.javaScriptEnabled = true
        w.settings.allowFileAccess = false
        w.settings.allowContentAccess = false
        w.settings.textZoom = (100 * Math.min(resources.configuration.fontScale, 1.3f)).toInt()
        w.setWebViewClient(Client())
        setContentView(w)
        w.loadUrl("$HOME/index.html")
        web = w
    }

    private inner class Client : WebViewClient() {
        override fun shouldInterceptRequest(view: WebView?, request: WebResourceRequest): WebResourceResponse {
            val u = request.url
            val path = u.path ?: "/"
            if (u.scheme != "https" || u.host != HOST) return answer(null)
            if (path.startsWith("/api/")) {
                val q = LinkedHashMap<String, String>()
                for (k in u.queryParameterNames) q[k] = u.getQueryParameter(k) ?: ""
                return answer(app.api.handle(path, q))
            }
            return try {
                val mime = when (path.substringAfterLast('.')) {
                    "html" -> "text/html"
                    "css" -> "text/css"
                    "js" -> "text/javascript"
                    "ttf" -> "font/ttf"
                    else -> "text/plain"
                }
                WebResourceResponse(mime, if (mime.startsWith("text")) "utf-8" else null, assets.open("www$path"))
            } catch (e: IOException) {
                answer(null)
            }
        }

        private fun answer(r: Reply?): WebResourceResponse =
            if (r == null) WebResourceResponse("text/plain", "utf-8", 404, "Not found", emptyMap<String, String>(), ByteArrayInputStream(ByteArray(0)))
            else WebResourceResponse(r.mime, "utf-8", 200, "OK", mapOf("Cache-Control" to "no-store"), ByteArrayInputStream(r.bytes))

        override fun shouldOverrideUrlLoading(view: WebView?, request: WebResourceRequest): Boolean = request.url.host != HOST

        /** The browser part of the app was ended (e.g. to free memory). The recording is not affected; show the page again. */
        override fun onRenderProcessGone(view: WebView?, detail: RenderProcessGoneDetail?): Boolean {
            web?.destroy()
            web = null
            if (app.platform.activity === this@MainActivity) createWeb() else finish()
            return true
        }
    }

    /** Colours of the status and navigation bars. */
    @Suppress("DEPRECATION")
    fun showBars(dark: Boolean) {
        val panel = Color.parseColor(if (dark) "#20262D" else "#F5F7F9")
        window.statusBarColor = panel
        window.navigationBarColor = panel
        window.decorView.setBackgroundColor(panel)
        window.decorView.systemUiVisibility = if (dark) 0 else LIGHT_STATUS_BAR or LIGHT_NAVIGATION_BAR
    }

    fun connectionChanged() {
        val on = app.engine.connected
        if (on && app.engine.ui("screen") == true) window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        else window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        // Without this permission the recording still runs, only its notification does not show.
        if (on && Build.VERSION.SDK_INT >= 33 && !asked && checkSelfPermission(POST_NOTIFICATIONS) != android.content.pm.PackageManager.PERMISSION_GRANTED) {
            asked = true
            requestPermissions(arrayOf(POST_NOTIFICATIONS), 2)
        }
    }

    override fun onStart() {
        super.onStart()
        app.platform.activity = this
        app.platform.clearAlarm()
        app.engine.portsChanged()
        connectionChanged()
        web?.onResume()
    }

    override fun onStop() {
        app.platform.activity = null
        web?.onPause()
        Thread { app.engine.idle() }.start()
        super.onStop()
    }

    override fun onDestroy() {
        web?.destroy()
        web = null
        super.onDestroy()
    }

    override fun onNewIntent(i: Intent?) {
        super.onNewIntent(i)
        if (i != null) handle(i)
    }

    /**
     * Like --port and --simulate of the desktop viewer:
     * adb shell am start -n isobarlogger.viewer/.MainActivity --es port 192.168.1.20   (or --ez simulate true)
     */
    private fun handle(i: Intent?) {
        val port = if (i?.getBooleanExtra("simulate", false) == true) isobarlogger.core.SIM_PORT else i?.getStringExtra("port") ?: return
        Thread { app.engine.connect(port) }.start()
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        val w = web ?: return super.onBackPressed()
        w.evaluateJavascript("app.back()") { if (it != "true") moveTaskToBack(true) }
    }

    // ---- opening and sharing files ----

    fun pickFiles() {
        val i = Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE).setType("*/*").putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true)
        try {
            @Suppress("DEPRECATION")
            startActivityForResult(i, PICK)
        } catch (e: ActivityNotFoundException) {
            app.engine.toast("This phone has no file picker.")
        }
    }

    @Deprecated("Deprecated in Java")
    override fun onActivityResult(code: Int, result: Int, data: Intent?) {
        @Suppress("DEPRECATION")
        super.onActivityResult(code, result, data)
        if (code != PICK || result != RESULT_OK || data == null) return
        val uris = ArrayList<Uri>()
        val clip = data.clipData
        if (clip != null) for (k in 0 until clip.itemCount) uris.add(clip.getItemAt(k).uri) else data.data?.let { uris.add(it) }
        val files = uris.map { Picked(it) }.filter { isobarlogger.core.stripExt(it.name) != it.name }
        if (files.isEmpty()) app.engine.toast("Recordings are .csv or .csv.gz files.") else app.engine.open(files)
    }

    /** A file from the picker. Files next to it cannot be seen: sensor 2 and the events have to be picked, too. */
    private inner class Picked(private val uri: Uri) : Source {
        override val id: String = uri.toString()
        override val name: String = contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use {
            if (it.moveToFirst()) it.getString(0) else null
        } ?: uri.lastPathSegment ?: "recording.csv"
        private val resolver = applicationContext.contentResolver
        override fun open(): InputStream = resolver.openInputStream(uri) ?: throw FileNotFoundException(name)
        override fun sibling(name: String): Source? = null
    }

    fun share(files: List<File>) {
        val uris = ArrayList(files.map { ShareProvider.uri(it) })
        val i = if (uris.size == 1) Intent(Intent.ACTION_SEND).putExtra(Intent.EXTRA_STREAM, uris[0])
        else Intent(Intent.ACTION_SEND_MULTIPLE).putParcelableArrayListExtra(Intent.EXTRA_STREAM, uris)
        i.type = if (files.all { it.name.endsWith(".csv") }) "text/csv" else "application/octet-stream"
        i.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        val clip = ClipData.newRawUri("recordings", uris[0])
        for (u in uris.drop(1)) clip.addItem(ClipData.Item(u))
        i.clipData = clip
        startActivity(Intent.createChooser(i, "Share the recording"))
    }

    companion object {
        private const val HOST = "appassets.androidplatform.net"
        private const val HOME = "https://$HOST"
        private const val PICK = 7
        private var asked = false
    }
}
