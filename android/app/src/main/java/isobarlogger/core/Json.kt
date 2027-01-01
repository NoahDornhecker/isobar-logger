package isobarlogger.core

/** Minimal JSON: objects are LinkedHashMap<String, Any?>, arrays ArrayList<Any?>, numbers Double. */
object Json {
    fun write(v: Any?): String {
        val sb = StringBuilder()
        put(sb, v)
        return sb.toString()
    }

    private fun put(sb: StringBuilder, v: Any?) {
        when (v) {
            null -> sb.append("null")
            is String -> str(sb, v)
            is Boolean -> sb.append(v)
            is Int -> sb.append(v)
            is Long -> sb.append(v)
            is Double -> when {
                !isNum(v) -> sb.append("null")
                v == Math.rint(v) && Math.abs(v) < 1e15 -> sb.append(v.toLong())
                else -> sb.append(v)
            }
            is Float -> put(sb, v.toDouble())
            is Map<*, *> -> {
                sb.append('{')
                var first = true
                for ((k, x) in v) {
                    if (!first) sb.append(',')
                    first = false
                    str(sb, k.toString())
                    sb.append(':')
                    put(sb, x)
                }
                sb.append('}')
            }
            is Iterable<*> -> list(sb, v.iterator())
            is Array<*> -> list(sb, v.iterator())
            is IntArray -> list(sb, v.iterator())
            is DoubleArray -> list(sb, v.iterator())
            else -> str(sb, v.toString())
        }
    }

    private fun list(sb: StringBuilder, it: Iterator<*>) {
        sb.append('[')
        var first = true
        while (it.hasNext()) {
            if (!first) sb.append(',')
            first = false
            put(sb, it.next())
        }
        sb.append(']')
    }

    private fun str(sb: StringBuilder, s: String) {
        sb.append('"')
        for (c in s) {
            when {
                c == '"' -> sb.append("\\\"")
                c == '\\' -> sb.append("\\\\")
                c == '\n' -> sb.append("\\n")
                c == '\r' -> sb.append("\\r")
                c == '\t' -> sb.append("\\t")
                c < ' ' || c == '\u2028' || c == '\u2029' -> sb.append(String.format("\\u%04x", c - '\u0000'))
                else -> sb.append(c)
            }
        }
        sb.append('"')
    }

    fun parse(s: String): Any? {
        val p = Parser(s)
        p.ws()
        val v = p.value()
        p.ws()
        if (p.i != s.length) throw IllegalArgumentException("JSON: text after the end")
        return v
    }

    @Suppress("UNCHECKED_CAST")
    fun obj(s: String?): Map<String, Any?> = try {
        if (s == null || s.isEmpty()) emptyMap() else (parse(s) as? Map<String, Any?>) ?: emptyMap()
    } catch (e: Exception) {
        emptyMap()
    }

    private class Parser(val s: String) {
        var i = 0
        fun fail(): Nothing = throw IllegalArgumentException("JSON: unexpected text at $i")
        fun ws() {
            while (i < s.length && s[i] <= ' ') i++
        }

        fun value(): Any? {
            if (i >= s.length) fail()
            val c = s[i]
            return when {
                c == '{' -> obj()
                c == '[' -> arr()
                c == '"' -> string()
                s.startsWith("true", i) -> { i += 4; true }
                s.startsWith("false", i) -> { i += 5; false }
                s.startsWith("null", i) -> { i += 4; null }
                else -> number()
            }
        }

        private fun number(): Double {
            val a = i
            while (i < s.length && (s[i] in '0'..'9' || s[i] == '-' || s[i] == '+' || s[i] == '.' || s[i] == 'e' || s[i] == 'E')) i++
            if (i == a) fail()
            return java.lang.Double.parseDouble(s.substring(a, i))
        }

        private fun string(): String {
            val sb = StringBuilder()
            i++
            while (true) {
                if (i >= s.length) fail()
                val c = s[i++]
                if (c == '"') return sb.toString()
                if (c != '\\') {
                    sb.append(c)
                    continue
                }
                if (i >= s.length) fail()
                when (val e = s[i++]) {
                    'n' -> sb.append('\n')
                    'r' -> sb.append('\r')
                    't' -> sb.append('\t')
                    'b' -> sb.append('\b')
                    'f' -> sb.append('\u000C')
                    'u' -> {
                        if (i + 4 > s.length) fail()
                        sb.append('\u0000' + Integer.parseInt(s.substring(i, i + 4), 16))
                        i += 4
                    }
                    else -> sb.append(e)
                }
            }
        }

        private fun arr(): ArrayList<Any?> {
            val out = ArrayList<Any?>()
            i++
            ws()
            if (i < s.length && s[i] == ']') {
                i++
                return out
            }
            while (true) {
                ws()
                out.add(value())
                ws()
                if (i >= s.length) fail()
                val c = s[i++]
                if (c == ']') return out
                if (c != ',') fail()
            }
        }

        private fun obj(): LinkedHashMap<String, Any?> {
            val out = LinkedHashMap<String, Any?>()
            i++
            ws()
            if (i < s.length && s[i] == '}') {
                i++
                return out
            }
            while (true) {
                ws()
                if (i >= s.length || s[i] != '"') fail()
                val k = string()
                ws()
                if (i >= s.length || s[i++] != ':') fail()
                ws()
                out[k] = value()
                ws()
                if (i >= s.length) fail()
                val c = s[i++]
                if (c == '}') return out
                if (c != ',') fail()
            }
        }
    }
}

// Typed access to parsed objects, with defaults.
fun Map<String, Any?>.num(k: String, d: Double): Double = (this[k] as? Number)?.toDouble() ?: d
fun Map<String, Any?>.int(k: String, d: Int): Int = (this[k] as? Number)?.toInt() ?: d
fun Map<String, Any?>.bool(k: String, d: Boolean): Boolean = (this[k] as? Boolean) ?: d
fun Map<String, Any?>.str(k: String, d: String): String = (this[k] as? String) ?: d
@Suppress("UNCHECKED_CAST")
fun Map<String, Any?>.map(k: String): Map<String, Any?> = (this[k] as? Map<String, Any?>) ?: emptyMap()
fun Map<String, Any?>.list(k: String): List<Any?> = (this[k] as? List<Any?>) ?: emptyList()

/** Like listOf/mapOf, but keeps the order and allows null values. */
fun obj(vararg p: Pair<String, Any?>): LinkedHashMap<String, Any?> {
    val m = LinkedHashMap<String, Any?>()
    for ((k, v) in p) m[k] = v
    return m
}
