package isobarlogger.core

// The board's text protocol (firmware/src/main.cpp), the sensor settings and the boards' IDs and names.

const val SIM_PORT = "SIMULATOR"
val WIFI_BOARDS = setOf("xiao_c6")  // #INFO board=...

/** Boards the firmware runs on: display name, highest chip-select pin. */
val BOARDS: Map<String, Pair<String, Int>> = linkedMapOf(
    "teensy41" to Pair("Teensy 4.1", 54), "pico" to Pair("Raspberry Pi Pico", 28),
    "pico2" to Pair("Raspberry Pi Pico 2", 28), "xiao_c6" to Pair("XIAO ESP32-C6", 21), "sim" to Pair("Simulator", 54)
)

fun boardName(board: String?): String = BOARDS[board ?: ""]?.first ?: (board ?: "")

fun csHint(board: String?): String = if (board == "xiao_c6") "Free pins: 0, 1, 2, 21 (D0–D3) and 16, 17 (D6, D7)."
else "Any free GPIO (0–${BOARDS[board ?: ""]?.second ?: 54}) that is not an I²C or SPI line."

fun defaultSettings(): LinkedHashMap<String, Any?> = obj(
    "sensor" to "auto", "bus" to "i2c", "addr" to "auto", "cs" to 10, "clk_khz" to 0,
    "osr_p" to 1, "osr_t" to 1,
    "osr_h" to 1,  // BME280 humidity, 0 = off; ignored by the other sensors
    "iir" to 0,
    "rate" to 0.0,  // 0 = max
    // second sensor; it uses the acquisition settings above. auto: use a second sensor if one is found
    "s2_mode" to "auto", "s2_bus" to "i2c", "s2_addr" to "auto", "s2_cs" to 9
)

private fun setCommand(verb: String, s: Map<String, Any?>, sensor: String, bus: String, addr: String, cs: Int): String =
    "$verb sensor=$sensor bus=$bus addr=$addr cs=$cs clk=${s.int("clk_khz", 0) * 1000} " +
        "osr_p=${s.int("osr_p", 1)} osr_t=${s.int("osr_t", 1)} osr_h=${s.int("osr_h", 1)} " +
        "iir=${s.int("iir", 0)} rate=${fmtG(s.num("rate", 0.0))}"

/**
 * Sensor 2 is switched off first, so it releases a sensor it may have taken over on auto; then sensor 1
 * gets its device and sensor 2 looks for a second one.
 */
fun configCommands(s: Map<String, Any?>): List<String> = listOf(
    "set2 sensor=off",
    setCommand("set", s, s.str("sensor", "auto"), s.str("bus", "i2c"), s.str("addr", "auto"), s.int("cs", 10)),
    if (s.str("s2_mode", "auto") == "off") "set2 sensor=off"
    else setCommand("set2", s, s.str("s2_mode", "auto"), s.str("s2_bus", "i2c"), s.str("s2_addr", "auto"), s.int("s2_cs", 9))
)

/** "#INFO a=1 b=2" -> {a: 1, b: 2} */
fun parseKv(line: String): LinkedHashMap<String, String> {
    val out = LinkedHashMap<String, String>()
    val parts = line.trim().split(' ')
    for (i in 1 until parts.size) {
        val eq = parts[i].indexOf('=')
        if (eq > 0) out[parts[i].substring(0, eq)] = parts[i].substring(eq + 1)
    }
    return out
}

fun kvLine(info: Map<String, String>): String = info.entries.joinToString(" ") { it.key + "=" + it.value }

/** "×p / ×T", plus " / ×H" when a BME280 measures humidity. */
fun osrText(info: Map<String, String>): String {
    var t = "×${info["osr_p"]} / ×${info["osr_t"]}"
    if (toInt(info["osr_h"]) > 0) t += " / ×${info["osr_h"]} (p / T / RH)"
    return t
}

fun sensorWhere(info: Map<String, String>): String {
    val bus = upper(info["bus"] ?: "").replace("I2C", "I²C")
    val at = info["addr"] ?: if (info.containsKey("cs")) "CS ${info["cs"]}" else ""
    return "${info["sensor"]} on $bus $at".trim()
}

// ---- hex, for WiFi names and passwords ----

fun toHex(text: String): String {
    val sb = StringBuilder()
    for (b in text.toByteArray(Charsets.UTF_8)) sb.append(String.format("%02X", b))
    return if (sb.isEmpty()) "-" else sb.toString()
}

fun fromHex(text: String): String {
    if (text == "-" || text.length % 2 != 0) return ""
    return try {
        String(ByteArray(text.length / 2) { Integer.parseInt(text.substring(2 * it, 2 * it + 2), 16).toByte() }, Charsets.UTF_8)
    } catch (e: NumberFormatException) {
        ""
    }
}

// ---- which board recorded the data (port of gui/boards.py) ----
// Every board reports a factory ID as its USB serial number, the XIAO also over WiFi. Names are kept per ID.

object BoardNames {
    const val MAX = 24  // characters; the name is part of file names

    /** One spelling: the XIAO's USB serial number has colons, over WiFi it sends its ID without. */
    fun norm(id: String?): String = upper((id ?: "").replace(Regex("[\\s:]+"), ""))

    fun clean(name: String): String {
        val s = name.trim().split(Regex("\\s+")).joinToString(" ")
        return (if (s.length > MAX) s.substring(0, MAX) else s).trim()
    }

    /** The name as the end of a file name: "_Window-sill", or "" without a name. */
    fun fileTag(name: String): String {
        var tag = name.replace(Regex("[<>:\"/\\\\|?*_\\s\\x00-\\x1f]+"), "-").trim('-', '.', ' ')
        if (lower(tag) == "sensor2" || lower(tag) == "events") tag += "-board"  // these endings mark the companion files
        return if (tag.isEmpty()) "" else "_$tag"
    }

    fun headerLine(id: String, name: String): String = "board_id=$id" + if (name.isEmpty()) "" else " board_name=$name"

    fun parseLine(body: String): Pair<String, String>? {
        val m = Regex("board_id=(\\S+)(?: board_name=(.*))?").matchEntire(body) ?: return null
        return Pair(m.groupValues[1], m.groupValues[2].trim())
    }

    /** Names of several boards as text, unnamed ones left out. */
    fun label(names: Collection<String>): String = names.filter { it.isNotEmpty() }.distinct().joinToString(", ")
}
