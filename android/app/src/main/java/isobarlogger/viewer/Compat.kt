package isobarlogger.viewer

// Android constants by value, so the sources also compile against an older platform jar (see tools/build_apk.sh).
// Android version numbers: 29 = Android 10, 30 = 11, 31 = 12, 33 = 13.

const val PENDING_MUTABLE = 1 shl 25  // PendingIntent.FLAG_MUTABLE, API 31
const val PENDING_IMMUTABLE = 1 shl 26  // PendingIntent.FLAG_IMMUTABLE
const val NOT_EXPORTED = 4  // Context.RECEIVER_NOT_EXPORTED, API 33
const val TYPE_CONNECTED_DEVICE = 16  // ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE, API 29
const val SHOW_NOTIFICATION_AT_ONCE = 1  // Notification.FOREGROUND_SERVICE_IMMEDIATE, API 31
const val LIGHT_STATUS_BAR = 0x2000  // View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR
const val LIGHT_NAVIGATION_BAR = 0x10  // View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR
const val POST_NOTIFICATIONS = "android.permission.POST_NOTIFICATIONS"  // API 33
