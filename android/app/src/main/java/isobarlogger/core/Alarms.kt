package isobarlogger.core

// Alarms (port of gui/alarms.py): pressure out of range, a sensor that stops sending, strong pulses,
// auto-save failing. Only while streaming live.
//
//   pressure  mean of the last second of sensor 1 below min or above max
//   stopped   no samples from a running sensor for 2 s (or five sample intervals at a slow fixed rate); a broken connection
//   pulse     a detected pulse with |peak| above the limit; shown for 10 s
//   saving    auto-save is on and cannot write (always on, without a switch)

const val STOPPED_S = 2.0
const val PULSE_SHOW_S = 10.0

fun defaultAlarms(): LinkedHashMap<String, Any?> = obj(
    "pressure" to false, "p_min" to 95000.0, "p_max" to 105000.0,
    "stopped" to true,
    "pulse" to false, "pulse_pa" to 40.0,
    "sound" to false
)

class AlarmChange(val text: String, val started: Boolean, val lasted: Double)

/** Which alarms are on; reports when one starts or clears. */
class AlarmMonitor {
    private class On(val since: Double, var text: String)

    private val active = LinkedHashMap<String, On>()
    val on: Boolean get() = active.isNotEmpty()
    val banner: String get() = active.values.joinToString(" · ") { it.text }

    /** conditions: name -> text while the condition holds, null when it does not. */
    fun update(conditions: Map<String, String?>, now: Double = monoS()): List<AlarmChange> {
        val changes = ArrayList<AlarmChange>()
        for ((name, text) in conditions) {
            val a = active[name]
            if (text != null && a == null) {
                active[name] = On(now, text)
                changes.add(AlarmChange(text, true, 0.0))
            } else if (text != null && a != null) {
                a.text = text  // keep the latest numbers
            } else if (a != null) {
                active.remove(name)
                changes.add(AlarmChange(a.text, false, now - a.since))
            }
        }
        return changes
    }
}
