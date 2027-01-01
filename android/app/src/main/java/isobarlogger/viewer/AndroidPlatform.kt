package isobarlogger.viewer

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.hardware.usb.UsbDevice
import android.hardware.usb.UsbManager
import android.media.AudioManager
import android.media.ToneGenerator
import android.net.ConnectivityManager
import android.net.LinkAddress
import android.net.Network
import android.net.NetworkCapabilities
import android.os.Build
import android.os.Environment
import android.os.Handler
import android.os.Looper
import isobarlogger.core.BoardNames
import isobarlogger.core.Host
import isobarlogger.core.Platform
import isobarlogger.core.SerialLink
import isobarlogger.core.UsbPort
import java.io.File
import java.net.DatagramSocket
import java.net.InetAddress
import java.net.Socket

/** Android behind the engine: USB, files, networks, notifications. */
class AndroidPlatform(private val app: LoggerApp) : Platform, Host {
    private val main = Handler(Looper.getMainLooper())
    private val usb = app.getSystemService(Context.USB_SERVICE) as UsbManager
    private val networks = app.getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
    private val notifications = app.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
    private var link: UsbLink? = null
    private var linkPort = ""
    private var permissionFor: ((Boolean) -> Unit)? = null

    /** The activity while it is on the screen. */
    @Volatile
    var activity: MainActivity? = null

    init {
        // left over from a process that was ended while it created one
        scratch.listFiles()?.forEach { it.delete() }
        notifications.createNotificationChannel(NotificationChannel(CHANNEL_RECORDING, "Running measurement", NotificationManager.IMPORTANCE_LOW))
        notifications.createNotificationChannel(NotificationChannel(CHANNEL_ALARMS, "Alarms", NotificationManager.IMPORTANCE_HIGH))
        val receiver = object : BroadcastReceiver() {
            override fun onReceive(c: Context, i: Intent) = usbEvent(i)
        }
        val filter = IntentFilter(ACTION_PERMISSION)
        filter.addAction(UsbManager.ACTION_USB_DEVICE_ATTACHED)
        filter.addAction(UsbManager.ACTION_USB_DEVICE_DETACHED)
        if (Build.VERSION.SDK_INT >= 33) app.registerReceiver(receiver, filter, NOT_EXPORTED) else app.registerReceiver(receiver, filter)
    }

    // ---- files ----

    override val scratch: File get() = File(app.cacheDir, "samples")
    override val prefsFile: File get() = File(app.filesDir, "settings.json")

    /** From Android 11 on, an app may create files in Documents and Download without a permission. */
    val mayWrite: Boolean
        get() = Build.VERSION.SDK_INT >= 30 || app.checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE) == PackageManager.PERMISSION_GRANTED

    override val defaultFolder: File
        get() = if (mayWrite) File(Environment.getExternalStorageDirectory(), "Documents/Isobar logs")
        else File(app.getExternalFilesDir(null) ?: app.filesDir, "Isobar logs")

    override fun folder(path: String): File? {
        val parts = path.split('/').map { it.trim() }.filter { it.isNotEmpty() }
        if (!mayWrite || parts.size < 2 || (parts[0] != "Documents" && parts[0] != "Download") || parts.any { it.startsWith(".") || it.contains(Regex("[<>:\"\\\\|?*]")) })
            return null
        return File(Environment.getExternalStorageDirectory(), parts.joinToString("/"))
    }

    override fun label(folder: File): String = folder.path.removePrefix(Environment.getExternalStorageDirectory().path + "/")

    // ---- USB ----

    private fun device(port: String): UsbDevice? = usb.deviceList[port.removePrefix(PREFIX)]

    override fun usbPorts(): List<UsbPort> = usb.deviceList.values.filter { UsbLink.dataInterface(it) != null }.map { d ->
        val name = when (d.vendorId) {
            0x16C0 -> "Teensy"
            0x2E8A -> "Raspberry Pi Pico"
            0x303A -> "XIAO ESP32-C6"
            else -> d.productName ?: "USB serial device"
        }
        val id = try {  // the factory ID of the board; only readable once the app may use the device
            if (usb.hasPermission(d)) d.serialNumber else null
        } catch (e: SecurityException) {
            null
        }
        UsbPort(PREFIX + d.deviceName, name, BoardNames.norm(id))
    }.sortedBy { it.name == "USB serial device" }

    override fun prepareUsb(port: String, done: (Boolean) -> Unit) {
        val d = device(port) ?: return done(true)  // opening it reports that it is gone
        if (usb.hasPermission(d)) return done(true)
        main.post {
            permissionFor?.invoke(false)
            permissionFor = done
            val i = Intent(ACTION_PERMISSION).setPackage(app.packageName)
            usb.requestPermission(d, PendingIntent.getBroadcast(app, 0, i, if (Build.VERSION.SDK_INT >= 31) PENDING_MUTABLE else 0))
        }
    }

    override fun usbLink(port: String): SerialLink = UsbLink(usb, port.removePrefix(PREFIX)).also {
        link = it
        linkPort = port
    }

    private fun usbEvent(i: Intent) {
        val d = i.getParcelableExtra<UsbDevice>(UsbManager.EXTRA_DEVICE)
        if (i.action == ACTION_PERMISSION) {
            val done = permissionFor ?: return
            permissionFor = null
            val ok = i.getBooleanExtra(UsbManager.EXTRA_PERMISSION_GRANTED, false) || (d != null && usb.hasPermission(d))
            Thread { done(ok) }.start()
            return
        }
        if (i.action == UsbManager.ACTION_USB_DEVICE_DETACHED && d != null && PREFIX + d.deviceName == linkPort) {
            val l = link
            link = null
            Thread { l?.close() }.start()  // ends a read that still waits
        }
        app.engine.portsChanged()
    }

    // ---- networks ----

    /** Networks of a local kind (WiFi, Ethernet) and their addresses. */
    private fun local(): List<Pair<Network, List<LinkAddress>>> = networks.allNetworks.mapNotNull { n ->
        val c = networks.getNetworkCapabilities(n)
        if (c == null || !(c.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) || c.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET))) null
        else networks.getLinkProperties(n)?.let { Pair(n, it.linkAddresses) }
    }

    private fun covers(a: LinkAddress, ip: InetAddress): Boolean {
        val x = a.address.address
        val y = ip.address
        if (x.size != y.size) return false
        for (bit in 0 until a.prefixLength) {
            val m = 0x80 shr (bit % 8)
            if ((x[bit / 8].toInt() xor y[bit / 8].toInt()) and m != 0) return false
        }
        return true
    }

    // A WiFi without internet is not the phone's default network. Without this, connections would go out over the mobile network.
    override fun bind(s: Socket, to: InetAddress) {
        try {
            local().firstOrNull { n -> n.second.any { covers(it, to) } }?.first?.bindSocket(s)
        } catch (e: Exception) {  // then the default network has to do
        }
    }

    override fun bind(s: DatagramSocket, local: InetAddress) {
        try {
            local().firstOrNull { n -> n.second.any { it.address == local } }?.first?.bindSocket(s)
        } catch (e: Exception) {
        }
    }

    // ---- running in the background, notifications ----

    override fun onActive(active: Boolean) {
        main.post {
            activity?.connectionChanged()
            if (!active) LoggerService.running?.finish()
            else try {
                app.startForegroundService(Intent(app, LoggerService::class.java))
            } catch (e: IllegalStateException) {  // Android 12 and newer: not allowed from the background
                app.engine.toast("Android does not let the app run in the background now. Keep it on the screen.")
            }
        }
    }

    override fun onProgress(title: String, text: String) {
        main.post { LoggerService.running?.show(title, text) }
    }

    override fun onAlarm(text: String?, started: Boolean, sound: Boolean) {
        main.post {
            if (text == null) notifications.cancel(ID_ALARM)
            else if (started && activity == null) {  // on the screen the red banner shows it
                notifications.notify(ID_ALARM, Notification.Builder(app, CHANNEL_ALARMS).setSmallIcon(R.drawable.ic_stat)
                    .setContentTitle("Alarm").setContentText(text).setStyle(Notification.BigTextStyle().bigText(text))
                    .setContentIntent(openApp()).setAutoCancel(true).build())
            }
            if (started && sound) try {
                val t = ToneGenerator(AudioManager.STREAM_ALARM, 90)
                t.startTone(ToneGenerator.TONE_CDMA_ALERT_CALL_GUARD, 800)
                main.postDelayed({ t.release() }, 1200)
            } catch (e: RuntimeException) {  // no audio output free
            }
        }
    }

    fun clearAlarm() = notifications.cancel(ID_ALARM)

    fun openApp(): PendingIntent = PendingIntent.getActivity(app, 0, Intent(app, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP), PENDING_IMMUTABLE)

    // ---- what only the activity can do ----

    override fun pickFiles() {
        main.post { activity?.pickFiles() }
    }

    override fun share(files: List<File>) {
        if (files.isNotEmpty()) main.post { activity?.share(files) }
    }

    override fun themeChanged(dark: Boolean) {
        main.post { activity?.showBars(dark) }
    }

    override fun keepScreenOn(on: Boolean) {
        main.post { activity?.connectionChanged() }
    }

    override val canShare = true

    companion object {
        const val PREFIX = "usb:"
        const val ACTION_PERMISSION = "isobarlogger.viewer.USB_PERMISSION"
        const val CHANNEL_RECORDING = "recording"
        const val CHANNEL_ALARMS = "alarms"
        const val ID_ALARM = 2
    }
}
