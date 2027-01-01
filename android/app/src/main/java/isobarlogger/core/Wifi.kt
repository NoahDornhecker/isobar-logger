package isobarlogger.core

import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.Inet4Address
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.NetworkInterface
import java.net.Socket
import java.net.SocketTimeoutException

// Boards with WiFi (XIAO ESP32-C6). On the network they answer with the same protocol as on USB, on TCP port 5810, and are
// found by a UDP broadcast ("ISOBAR?"), so their address may change. (Port of gui/wifi.py.)

const val WIFI_PORT = 5810

/** Makes a socket use the WiFi when the phone's default connection is the mobile network. */
interface SocketBinder {
    fun bind(s: Socket, to: InetAddress) {}
    fun bind(s: DatagramSocket, local: InetAddress) {}
}

/** Whether the text is a network address (192.168.1.20, name.local, host:port). */
fun isAddress(text: String): Boolean =
    Regex("[A-Za-z0-9-]+(\\.[A-Za-z0-9-]+)+(:\\d+)?|[A-Za-z0-9-]+:\\d+|localhost").matches(text)

fun splitAddress(text: String): Pair<String, Int> {
    val i = text.indexOf(':')
    return if (i < 0) Pair(text, WIFI_PORT) else Pair(text.substring(0, i), toInt(text.substring(i + 1), WIFI_PORT))
}

fun addressText(ip: String, port: String?): String = if (port == null || port == WIFI_PORT.toString()) ip else "$ip:$port"

class FoundBoard(val id: String, val board: String, val address: String)

/** Boards that answer on the local network. Blocks for `timeoutMs`. extra: more addresses to ask (for tests). */
fun discoverBoards(binder: SocketBinder? = null, timeoutMs: Int = 800, extra: List<InetSocketAddress> = emptyList()): List<FoundBoard> {
    // One socket per network interface: a broadcast only leaves through the interface it is bound to.
    val sockets = ArrayList<Pair<DatagramSocket, List<InetSocketAddress>>>()
    try {
        for (nic in NetworkInterface.getNetworkInterfaces()) {
            if (!nic.isUp || nic.isLoopback || nic.isPointToPoint) continue
            for (a in nic.interfaceAddresses) {
                val ip = a.address
                if (ip !is Inet4Address) continue
                val to = ArrayList<InetSocketAddress>()
                to.add(InetSocketAddress("255.255.255.255", WIFI_PORT))
                if (a.broadcast != null) to.add(InetSocketAddress(a.broadcast, WIFI_PORT))
                try {
                    val s = DatagramSocket(InetSocketAddress(ip, 0))
                    s.broadcast = true
                    binder?.bind(s, ip)
                    s.soTimeout = 15
                    sockets.add(Pair(s, to))
                } catch (e: Exception) {
                }
            }
        }
    } catch (e: Exception) {
    }
    if (extra.isNotEmpty()) sockets.add(Pair(DatagramSocket().also { it.soTimeout = 15 }, extra))
    val found = LinkedHashMap<String, FoundBoard>()
    val ask = "ISOBAR?\n".toByteArray()
    try {
        val end = monoS() + timeoutMs / 1000.0
        var again = 0.0
        val buf = ByteArray(256)
        while (monoS() < end && sockets.isNotEmpty()) {
            if (monoS() >= again) {  // UDP may get lost: ask more than once
                again = monoS() + timeoutMs / 3000.0
                for ((s, to) in sockets) for (t in to) try {
                    s.send(DatagramPacket(ask, ask.size, t))
                } catch (e: Exception) {
                }
            }
            for ((s, _) in sockets) {
                val p = DatagramPacket(buf, buf.size)
                try {
                    s.receive(p)
                } catch (e: SocketTimeoutException) {
                    continue
                } catch (e: Exception) {
                    Thread.sleep(5)
                    continue
                }
                val line = String(p.data, 0, p.length, Charsets.UTF_8).trim()
                if (!line.startsWith("#HELLO isobar")) continue
                val kv = parseKv(line)
                val id = kv["id"] ?: continue
                found[id] = FoundBoard(id, kv["board"] ?: "", addressText(p.address.hostAddress!!, kv["port"]))
            }
        }
    } finally {
        for ((s, _) in sockets) s.close()
    }
    return found.values.toList()
}

fun signalQuality(rssi: Int): String = if (rssi >= -60) "good" else if (rssi >= -72) "fair" else "weak"

/** What the WiFi section of the settings shows: the board's network, the networks it receives, how a change went. */
class WifiPanel(private val knownAddress: (String) -> String) {
    var link = ""  // how the board is connected: "usb", "wifi" or "" (not at all)
        private set
    var text = "Connect the board by USB to choose its network."
        private set
    var ok = true
        private set
    var address = ""  // where the board answers on WiFi
        private set
    var ssid = ""
        private set
    var saved = false
        private set
    var sleep: Boolean? = null  // null: not reported (yet)
        private set
    var searching = false
        private set
    var joined = 0  // counts successful changes: the app then forgets the password typed in
        private set
    val networks = ArrayList<Map<String, Any?>>()
    private var trying = ""  // network sent to the board, no result yet
    private var problem = ""  // why the last one did not work

    fun setLink(l: String) {
        link = l
        sleep = null
        saved = false
        trying = ""
        problem = ""
        address = ""
        ssid = ""
        searching = false
        networks.clear()
        if (l == "wifi") show("Connected over WiFi. To change the network, connect the board by USB.")
        else if (l == "usb") show("Asking the board …")
        else show("Connect the board by USB to choose its network.")
    }

    private fun show(t: String, good: Boolean = true) {
        text = t
        ok = good
    }

    fun signal(rssi: Int) = show("Connected over WiFi, signal $rssi dBm (${signalQuality(rssi)}). " +
        "To change the network, connect the board by USB.")

    /** A #WIFI, #NET or #NETS line. Returns the values of a #WIFI line. */
    fun received(line: String): Map<String, String>? {
        val kv = parseKv(line)
        val name = fromHex(kv["ssid"] ?: "-")
        if (line.startsWith("#NETS")) {
            searching = false
            if (kv["error"] == "1") show("The board could not search for networks. Try again.", false)
            else if (kv["n"] == "0") show("The board receives no network. It only has 2.4 GHz WiFi.", false)
        } else if (line.startsWith("#NET")) {
            networks.add(obj("ssid" to name, "hex" to kv["ssid"], "rssi" to toInt(kv["rssi"]), "sec" to kv["sec"]))
        } else if (line.startsWith("#WIFI")) {
            state(kv, name)
            return kv
        }
        return null
    }

    private fun state(kv: Map<String, String>, name: String) {
        kv["sleep"]?.let { sleep = it == "1" }  // not in older firmware
        address = kv["ip"]?.let { addressText(it, kv["port"]) } ?: ""
        saved = kv["saved"] == "1"
        when (kv["state"]) {
            "connected" -> {
                val rssi = toInt(kv["rssi"])
                if (trying == name && trying.isNotEmpty()) {
                    problem = ""
                    trying = ""
                    joined++
                }
                ssid = name
                show("$problem Connected to $name, address $address, signal $rssi dBm (${signalQuality(rssi)}).".trim(), problem.isEmpty())
            }
            "paused" -> {  // USB is in use; the address is from the last time on the network
                if (address.isEmpty()) address = knownAddress(kv["id"] ?: "")
                ssid = name
                show("$problem $name is saved${if (address.isEmpty()) "" else ", address $address"}. The radio is off while the data comes over USB.".trim(), problem.isEmpty())
            }
            "joining" -> if (problem.isEmpty()) show("Joining $name …")
            "failed" -> {
                val why = when (kv["reason"]) {
                    "password" -> "the password is probably wrong"
                    "notfound" -> "the board does not receive it (it only has 2.4 GHz WiFi)"
                    else -> "no connection (code ${kv["code"] ?: "?"})"
                }
                problem = "Could not join $name: $why${if (saved) "." else ". It was not saved."}"
                trying = ""
                show(problem, false)
            }
            else -> if (problem.isEmpty()) show("No network set")
        }
    }

    fun find(): String {
        networks.clear()
        searching = true
        return "wifi scan"
    }

    /** The command to join a network, or null with the reason in `text`. */
    fun join(name: String, password: String): String? {
        val known = networks.firstOrNull { it["ssid"] == name }
        val hex = (known?.get("hex") as? String) ?: toHex(name)  // as received, whatever its encoding
        val n = password.toByteArray(Charsets.UTF_8).size
        if (name.isEmpty()) show("Choose a network first.", false)
        else if (hex.length > 64) show("This network name is too long.", false)
        else if (known?.get("sec") == "enterprise") show("$name needs a user name (enterprise login). The board only supports networks with a password.", false)
        else if (n > 0 && !(n in 8..63 || Regex("[0-9A-Fa-f]{64}").matches(password))) show("A WiFi password has 8 to 63 characters.", false)
        else {
            trying = name
            problem = ""
            show("Joining $name …")
            return "wifi join $hex ${toHex(password)}"
        }
        return null
    }
}
