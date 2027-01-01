import isobarlogger.core.*
import java.io.File

// Prints what the Kotlin core computes for a recording, as JSON, for desktop/test_parity.py.
fun main(a: Array<String>) {
    val arena = Arena(File(a[0], "cache"))
    val rec = readRecords(a.drop(1).map { DiskSource(File(it)) }, arena) {}
    val s = rec.store
    val s2 = rec.store2
    val out = obj("midnight" to rec.midnight, "n" to s.n, "n2" to s2.n, "info1" to rec.info1, "info2" to rec.info2, "boards" to rec.boards,
        "notes" to rec.events.map { listOf(it.kind, it.t, it.text) })
    val ends = listOf(0, 1, s.n / 3, s.n / 2, s.n - 1)
    out["samples"] = ends.map { i -> (0 until 6).map { s.get(it, i) } }
    s.setFilters(0.1, 10.0)
    val pick = (0 until s.n step 997).toList()
    out["lp"] = pick.map { s.get(C_LP, it) }
    out["hp"] = pick.map { s.get(C_HP, it) }
    // envelopes: must hold every extremum
    out["env"] = listOf(Triple(C_P, 0, s.n), Triple(C_P, 12345, s.n - 777), Triple(C_DT, 100, s.n), Triple(C_LP, 5000, s.n - 1)).map { (c, x, y) ->
        val (i, v) = s.envelope(c, x, y, 400)
        listOf(i.size, i[0], i[i.size - 1], v.filter { isNum(it) }.sorted().first(), v.filter { isNum(it) }.sorted().last())
    }
    out["limits"] = s.limits(C_P).toList()
    for ((name, st) in listOf("drop1" to s, "drop2" to s2)) if (st.n > 0) {
        val d = Dropouts()
        d.update(st)
        out[name] = listOf(d.lost, d.missed, d.gaps, d.longest, d.lastT, d.lastDt)
    }
    val det = EventDetector(5.0)
    val ev = ArrayList<Event>()
    while (true) {
        val before = ev.size
        ev.addAll(det.update(s, if (s2.n > 0) s2 else null))
        if (ev.size == before && det.update(s, if (s2.n > 0) s2 else null).also { ev.addAll(it) }.isEmpty()) {
            // a step without an event is not the end: go on until nothing changes any more
            if (++idle > 20) break
        } else idle = 0
    }
    out["events"] = ev.map { listOf(it.t, it.peak, it.fwhmMs, it.riseMs, it.durS, it.peak2, it.delayMs, it.cls) }
    out["rate"] = EventDetector.sampleRate(s)
    val k = Math.min(s.n, 200000)
    val x = s.slice(C_P, s.n - k, s.n)
    val r = analyze(meanSpacing(s.slice(C_DT, s.n - k, s.n)), s.last(C_T) - s.get(C_T, s.n - k), x)
    out["fs"] = r.fs
    out["f"] = r.f.filterIndexed { i, _ -> i % 37 == 0 }
    out["asd"] = r.asd.filterIndexed { i, _ -> i % 37 == 0 }
    out["tau"] = r.tau
    out["adev"] = r.adev
    out["summary"] = listOf(r.floor, r.adevMin, r.tauMin, r.sigma)
    out["sigma2s"] = detrendedStd(s.slice(C_T, s.n - 900, s.n), s.slice(C_P, s.n - 900, s.n))
    println(Json.write(out))
}

private var idle = 0
