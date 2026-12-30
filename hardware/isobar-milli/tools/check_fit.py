"""Fit and printability check of the case against the nominal boards. Exit code 1 if anything fails.

    python tools/check_fit.py
"""
import itertools
import pathlib
import sys
import tempfile

import numpy as np
import trimesh
from OCP.BRepExtrema import BRepExtrema_DistShapeShape
from shapely import maximum_inscribed_circle
from shapely.geometry import Polygon
from shapely.ops import unary_union

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import electronics as el  # noqa: E402
from electronics import c  # noqa: E402

RESTS = {"pico", "sensor", "magnets"}                                       # these touch the base on purpose
MIN_GAP = {"base": {"usb": .05, "pico_pads": .1, "sensor_pads": .1, "plug": .1, "joints": .2, "wire_3V3": .09, "wire_GND": .09, "wire_SDA": .09, "wire_SCL": .09},
           "lid": {"pico": .1, "pico_pads": .1, "wire_SDA": .09, "sensor": .1, "usb": .15, "plug": .1}}
DEFAULT = .25


def volume(a, b):
    return sum(s.Volume() for s in a.intersect(b).solids().vals())


def gap(a, b):
    return BRepExtrema_DistShapeShape(a.val().wrapped, b.val().wrapped).Value()


def main():
    bad = []

    def report(ok, text):
        print(("ok    " if ok else "FAIL  ") + text)
        if not ok:
            bad.append(text)

    parts, crush = el.parts(), c.CRUSH
    parts.update({f"{n} (Pico without W)": s for n, s in el.parts("pico").items() if n == "pico_smd"})
    base, lid = c.make_base(), c.make_lid()
    for host, shape, want in (("base", base, {"pico"}), ("lid", lid, {"pico", "pico_pads", "sensor"})):
        hit = {n: volume(shape, s) for n, s in parts.items()}
        hit = {n: v for n, v in hit.items() if v > 1e-3}
        report(set(hit) == want and max(hit.values()) < .5, f"{host}: ribs and tips press only on {', '.join(sorted(hit))} ({sum(hit.values()):.2f} mm3 to give way)")
    c.CRUSH = None                                               # everything below without the ribs and tips
    base, lid = c.make_base(), c.make_lid()
    parts["magnets"] = el.magnets()
    print(f"outer size {c.SIZE[0]:.1f} x {c.SIZE[1]:.1f} x {c.SIZE[2]:.1f} mm\n")
    for name, b in (("base", base), ("base_strong", c.make_base(c.BEAD_STRONG))):
        touch = b.intersect(lid).solids().vals()                 # wanted: the beads press lightly on the lower flank of the grooves
        deep = max((min(s.BoundingBox().ylen, s.Volume() / c.BEAD_L / c.BEAD) for s in touch), default=0)
        on_beads = all(abs(abs(s.Center().y) - c.YI - c.LIP_T - .35) < .3 and min(abs(s.Center().x - x) for x in c.BEAD_X) < .2 for s in touch)
        report(len(touch) == 2 * len(c.BEAD_X) and on_beads and deep < .08, f"{name}: lid touches only the snap beads, {deep:.2f} mm preload")
    for sens in (c.SENS_W / 2, c.PICO_W / 2):                     # a tongue bends inwards by the full overlap when the lid snaps on
        root, tip, edge = c.TONGUE_Z, c.SPLIT + c.BEAD_Z + c.BEAD_STRONG, c.z_sens
        q = (edge - root) / (tip - root)
        bend = (c.BEAD_STRONG - c.FIT) * q * q * (3 - q) / 2
        report(c.YI - sens > bend, f"bent tongue clears the board edge: {c.YI - sens:.2f} mm free, {bend:.2f} mm needed")
    wires = [n for n in parts if n.startswith("wire")]
    pairs = list(itertools.combinations(wires, 2)) + [(w, o) for w in wires for o in ("magnets", "bmp", "smd", "pico_smd")]
    tight = min((gap(parts[a], parts[b]), a, b) for a, b in pairs)
    report(tight[0] > .05, f"wires of {el.WIRE_D} mm do not touch each other or anything else: smallest gap {tight[0]:.2f} mm ({tight[1]}, {tight[2]})")
    for sig, a, b in el.WIRES:                                   # and stay clear of the solder joints of the others
        near = min((BRepExtrema_DistShapeShape(parts[f"wire_{sig}"].val().wrapped, el.joint(*q).val().wrapped).Value(), s2) for s2, a2, b2 in el.WIRES if s2 != sig for q in (c.PIN(a2), el.sens_pin(b2)))
        report(near[0] > .05, f"{sig} wire clears the other joints: {near[0]:.2f} mm ({near[1]})")
    for host, shape in (("base", base), ("lid", lid)):
        worst = (9, "")
        for n, s in parts.items():
            v, g = volume(shape, s), gap(shape, s)
            need = 0 if host == "base" and n in RESTS else MIN_GAP[host].get(n, DEFAULT)
            if v > 1e-3 or g < need - 1e-6:
                report(False, f"{host}: {n} gap {g:.2f} mm (needs {need}), overlap {v:.2f} mm3")
            if need:
                worst = min(worst, (g, n))
        report(True, f"{host}: smallest gap {worst[0]:.2f} mm ({worst[1]})")
    hits = []
    for dz in np.arange(.3, 8, .55):                              # lift the lid straight up
        up = lid.translate((0, 0, float(dz)))
        hits += [n for n, s in parts.items() if n != "plug" and volume(up, s) > 1e-3]
        stuck = base.intersect(up).solids().size()
        if stuck not in (0, 2 * len(c.BEAD_X)):
            hits.append(f"base at {dz:.1f} mm")
    report(not hits, "lid lifts straight off, only the snap beads touch" + (f": {hits}" if hits else ""))

    c.CRUSH = crush
    with tempfile.TemporaryDirectory() as tmp:
        c.export_parts(tmp)
        for f in sorted(pathlib.Path(tmp, "stl").glob("*.stl")):
            m = trimesh.load(f)
            z = m.triangles_center[:, 2] - m.bounds[0][2]
            steep = (m.face_normals[:, 2] < -np.sin(np.radians(46))) & (z > .05)      # overhangs flatter than 45 degrees
            flat = unary_union([Polygon(t[:, :2]).buffer(.002) for t in m.triangles[steep] if Polygon(t[:, :2]).area > 1e-6])
            span = max((2 * maximum_inscribed_circle(p, .02).length for p in getattr(flat, "geoms", [flat]) if not p.is_empty), default=0)
            report(m.is_watertight and m.body_count == 1, f"{f.name}: watertight, one body, {m.volume / 1000:.2f} cm3")
            report(span < 4, f"{f.name}: widest bridge {span:.1f} mm")
    print("\nfit check " + ("FAILED" if bad else "passed"))
    return bool(bad)


if __name__ == "__main__":
    sys.exit(main())
