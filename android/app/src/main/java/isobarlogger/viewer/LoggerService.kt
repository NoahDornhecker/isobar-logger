package isobarlogger.viewer

import android.app.Notification
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.net.wifi.WifiManager
import android.os.Build
import android.os.IBinder
import android.os.PowerManager

/** Keeps the app running while a board is connected, with the screen off or another app in front. */
class LoggerService : Service() {
    private var wake: PowerManager.WakeLock? = null
    private var wifi: WifiManager.WifiLock? = null
    private val app get() = application as LoggerApp

    override fun onBind(i: Intent?): IBinder? = null

    override fun onStartCommand(i: Intent?, flags: Int, id: Int): Int {
        running = this
        val n = notification("Isobar Logger", "Connecting")
        try {
            if (Build.VERSION.SDK_INT >= 29) startForeground(ID, n, TYPE_CONNECTED_DEVICE) else startForeground(ID, n)
        } catch (e: RuntimeException) {  // Android restarted it in the background, but does not let it run there
            finish()
            return START_NOT_STICKY
        }
        if (i == null) {  // Android had ended the app to free memory and starts it again: go on recording
            Thread { app.engine.connect(app.engine.port) }.start()
        } else if (i.action == ACTION_DISCONNECT) {
            Thread { app.engine.disconnect() }.start()
            return START_NOT_STICKY
        } else if (!app.engine.connected) {  // it was over before the service had started
            finish()
            return START_NOT_STICKY
        }
        if (wake == null) {
            wake = (getSystemService(Context.POWER_SERVICE) as PowerManager).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "isobarlogger:recording").also {
                it.setReferenceCounted(false)
                it.acquire()
            }
            @Suppress("DEPRECATION")
            wifi = (applicationContext.getSystemService(Context.WIFI_SERVICE) as WifiManager)
                .createWifiLock(WifiManager.WIFI_MODE_FULL_HIGH_PERF, "isobarlogger:recording").also {
                    it.setReferenceCounted(false)
                    it.acquire()
                }
        }
        return START_STICKY
    }

    fun show(title: String, text: String) {
        (getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager).notify(ID, notification(title, text))
    }

    private fun notification(title: String, text: String): Notification {
        val stop = PendingIntent.getService(this, 1, Intent(this, LoggerService::class.java).setAction(ACTION_DISCONNECT), PENDING_IMMUTABLE)
        val b = Notification.Builder(this, AndroidPlatform.CHANNEL_RECORDING).setSmallIcon(R.drawable.ic_stat).setContentTitle(title).setContentText(text)
            .setContentIntent(app.platform.openApp()).setOngoing(true).setOnlyAlertOnce(true).setShowWhen(false)
            .addAction(Notification.Action.Builder(null as android.graphics.drawable.Icon?, "Disconnect", stop).build())
        if (Build.VERSION.SDK_INT >= 31) b.setForegroundServiceBehavior(SHOW_NOTIFICATION_AT_ONCE)
        return b.build()
    }

    fun finish() {
        running = null
        wake?.release()
        wifi?.release()
        wake = null
        wifi = null
        @Suppress("DEPRECATION")
        stopForeground(true)
        stopSelf()
    }

    override fun onDestroy() {
        if (running === this) running = null
        wake?.release()
        wifi?.release()
        super.onDestroy()
    }

    companion object {
        private const val ID = 1
        const val ACTION_DISCONNECT = "disconnect"

        @Volatile
        var running: LoggerService? = null
    }
}
