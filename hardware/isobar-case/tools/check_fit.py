"""Fit check: collisions, clearances, closing path, screws, keyholes and mesh health.

    python tools/check_fit.py        exit code 1 if anything fails; writes tools/facts.json
"""
import json
import math
import pathlib
import sys

import trimesh
from OCP.BRepExtrema import BRepExtrema_DistShapeShape
from shapely.ops import unary_union

import electronics as el
from electronics import bx, c, cq

ROOT = pathlib.Path(__file__).resolve().parents[1]
PETG = 1.27                                    # g/cm3

# smallest accepted gap [mm] to (base, lid); None = touching is intended
MIN_GAP = {"perf": (None, .1), "female": (1.5, .7), "male": (3, .9), "pins": (2, 1.2), "pico": (3, .8), "usb": (3, .7),
           "chip": (3, 2), "boot": (3, 2), "led": (3, 2), "sensor": (3, 1.2), "ring": (3, 2), "bmp": (3, 3), "smd": (3, 3),
           "pads": (.3, .15), "plug": (2, .3), "wiring": (.1, 1)}


def vol(a, b):
    return sum(s.Volume() for s in a.intersect(b).solids().vals())


def gap(a, b):
    return BRepExtrema_DistShapeShape(a.val().wrapped, b.val().wrapped).Value()


MIN_GAP_OLED = {"oled_pcb": 0, "oled_glass": .15, "oled_header": .5, "oled_plug": .5, "oled_back": .5}   # to the OLED lid
OLED_AIR = {"oled_pcb": 4, "oled_header": 2, "oled_plug": 2, "oled_back": 2.5, "oled_screws": 2.5}       # to everything on the perfboard


def run():
    bad = []

    def test(ok, text):
        print(("  ok    " if ok else "  FAIL  ") + text)
        if not ok:
            bad.append(text)

    base, lid, plate, p = c.make_base(), c.make_lid(), c.make_plate(), el.parts()
    p.pop("silk")
    print("Solids")
    lid2, disp = c.make_lid(oled=True), el.oled()
    for n, s in (("base", base), ("lid", lid), ("OLED lid", lid2), ("wall plate", plate)):
        test(s.val().isValid() and s.solids().size() == 1, f"{n}: one valid solid")
    test(vol(base, plate) < 1e-3, "base and wall plate do not overlap")
    for n, q in (("lid", lid), ("OLED lid", lid2)):
        touch = base.intersect(q).solids().vals()                 # wanted: the beads press lightly on the edges of their grooves
        on_beads = all(c.CLR + c.LIP_T < abs(s.Center().y - c.PCB_W / 2) - c.PCB_W / 2 < c.CLR + c.LIP_T + c.BEAD for s in touch)
        press = sum(s.Volume() for s in touch) / (4 * c.BEAD_L * c.BEAD)
        test(len(touch) in (0, 4) and on_beads and press < .05, f"closed {n} touches only the snap beads, {press:.2f} mm preload")

    print("Clearances to the electronics [mm]")
    for n, limits in MIN_GAP.items():
        for part, shape, lim in (("base", base, limits[0]), ("lid", lid, limits[1]), ("OLED lid", lid2, limits[1])):
            v = vol(shape, p[n])
            g = gap(shape, p[n]) if v < 1e-3 else -1
            test(v < 1e-3 and (lim is None or g >= lim), f"{n:7s} to {part}: {g:5.2f}" + ("" if lim is None else f"  (min {lim})"))

    print("Display in the OLED lid [mm]")
    for n, lim in MIN_GAP_OLED.items():
        v, g = vol(lid2, disp[n]), gap(lid2, disp[n])
        test(v < 1e-3 and g >= lim, f"{n:11s} to OLED lid: {g:5.2f}  (min {lim})")
    test(min(gap(lid2.intersect(bx(0, 0, c.TOTAL + c.OLED_RAISE - .7, 70, 50, 99)), disp["oled_screws"]), 9) >= .5, "display screws end at least 0.5 mm below the lid surface")
    boards = [k for k in ("perf", "female", "male", "pins", "pico", "usb", "chip", "boot", "sensor", "smd")]
    for n, lim in OLED_AIR.items():
        g, k = min((gap(disp[n], p[k]), k) for k in boards)
        test(g >= lim, f"{n:11s} to the boards below: {g:5.2f} at {k}  (min {lim})")

    print("Closing the lid")
    for tag, top, extra in (("lid", lid, []), ("OLED lid", lid2, [disp[k] for k in ("oled_pcb", "oled_back", "oled_header", "oled_plug")])):
        for dz in (.5, 1, 2, 3, 4, 8):
            up, add = top.translate((0, 0, dz)), [e.translate((0, 0, dz)) for e in extra]
            hit = [k for k in ("female", "pico", "usb", "sensor", "pins", "perf", "pads") if any(vol(q, p[k]) > 1e-3 for q in [up] + add)]
            pieces = len(base.intersect(up).solids().vals())
            test(not hit and pieces in (0, 4), f"{tag}, {dz} mm above seat: {'only the 4 snap beads touch' if pieces else 'free'}" + (f", hits {hit}" if hit else ""))

    print("Screws, inserts, magnets, keyholes")
    for pl in (False, True):
        h, tag = el.hardware(pl), "M2x16 + wall plate" if pl else "M2x12"
        others = (base, lid, lid2, plate) if pl else (base, lid, lid2)
        clash = sum(vol(q, h[k]) for q in others for k in ("insert", "screw", "magnet") if k in h) + vol(p["perf"], h["screw"])
        test(clash < 1e-3 and h["thread_mm"] >= 3, f"{tag}: {h['thread_mm']:.1f} mm of thread engaged, no clash")
    clash = 0
    for k in range(6):
        for y in c.KEY_Y:
            x = c.KEY_X + .01 + (c.KEY_TRAVEL - .02) * k / 5
            s = (cq.Workplane("XY", origin=(x, y, -12)).circle(2).extrude(10)
                 .union(cq.Workplane("XY", origin=(x, y, -c.PLATE_T + c.KEY_LIP + .05)).circle(4).extrude(2.3)))
            clash += vol(plate, s) + vol(base, s)
    test(clash < 1e-3, "wall screw (4 mm shank, 8 mm head) slides through both keyholes")

    print("Print files")
    grams = {}
    for n in ("base", "lid", "wall_plate", "lid_oled", "oled_test"):
        m = trimesh.load(ROOT / "stl" / f"isobar_case_{n}.stl")
        grams[n] = m.volume / 1000 * PETG
        test(m.is_watertight and m.body_count == 1 and abs(m.bounds[0][2]) < 1e-3,
             f"{n}: watertight, one body, sits on z = 0, at most {grams[n]:.0f} g PETG")

    top = unary_union(c.isobars()[1]).area
    slot = lambda n, sig: sum(w * h - (1 - math.pi / 4) * w * w for _, h, w, _ in c.slot_row(n, 3.5, 0, sig, 0))
    facts = {"outer_mm": [round(c.PCB_L + 2 * c.OFF, 1), round(c.PCB_W + 2 * c.OFF, 1), round(c.TOTAL, 1)],
             "oled_height_mm": round(c.TOTAL + c.OLED_RAISE, 1), "plate_mm": c.PLATE_T, "grams": {k: round(v) for k, v in grams.items()},
             "vent_mm2": round(top + 2 * slot(9, 8.5) + slot(5, 6.5), -1),
             "usb_recess_mm": round(c.OFF + c.PICO_XY[0] - 1.3, 1)}
    (ROOT / "tools" / "facts.json").write_text(json.dumps(facts, indent=1) + "\n", encoding="utf-8", newline="\n")
    print("\nAll checks passed." if not bad else f"\n{len(bad)} check(s) failed:\n  " + "\n  ".join(bad))
    return not bad


if __name__ == "__main__":
    sys.exit(0 if run() else 1)
