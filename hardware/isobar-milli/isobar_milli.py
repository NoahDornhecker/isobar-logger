"""
Isobar milli - Raspberry Pi Pico or Pico W + DFRobot Fermion BMP581 (SEN0667), end to end, four wires.

    pip install -r tools/requirements.txt
    python isobar_milli.py            # writes stl/ (print orientation) and step/ only
    python tools/build.py            # the full chain: parts, fit check, figures, readmes

Coordinates [mm]: x = 0 is the USB edge of the Pico, x runs towards the sensor,
y = 0 is the centre line, z = 0 is the table. Seen from above with USB on the left,
pins 1-20 are at the bottom (y < 0) and pins 21-40 at the top.
"""
import pathlib
import sys

import cadquery as cq
import numpy as np
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union

# ------------------------------------------------------------------ boards
PICO_L, PICO_W, PICO_T = 51.0, 21.0, 1.0                # Pico, Pico W, Pico 2 and Pico 2 W are the same here
USB_OUT, USB_SHELL, USB_Z = 1.3, (7.5, 2.74), 1.37      # overhang, shell size, shell centre above the board
USB_LIP = 0.45                                          # the mouth of a micro-USB socket is flared by up to this much
BOOTSEL = (12.0, -3.5)
LED     = (4.8, -5.7)
PIN = lambda n: (1.37 + 2.54 * ((n - 1) if n <= 20 else (40 - n)), -8.89 if n <= 20 else 8.89)     # board pin number -> x, y
SENS_L, SENS_W, SENS_T = 16.0, 19.0, 1.0                # header row faces the Pico
SENS_HDR, SENS_CHIP = 1.68, 13.24                       # header row and chip, from the header-side edge
SENS_HOLE = (13.5, 7.0)                                 # 2 mm holes, from the header-side edge / centre line

# ------------------------------------------------------------------ case
FLOOR, UNDER = 1.4, 4.0                                 # floor; room for solder joints and two layers of 22 AWG wire
WALL, WALL_USB = 2.8, 1.5                               # the USB end is thinner so that any plug seats fully
GAP_X, GAP_Y = 0.25, 0.30                               # around the boards
DIVIDER, MOAT = 1.5, 4.0                                # two walls (part of the lid) with air between them: keeps heat and metal away from sensor and antenna
LID_T, TOP_AIR = 1.8, 0.75                              # lid thickness, air above the USB shell
R_OUT, CH_TOP, CH_SEAM, CH_BOT = 4.4, 1.2, 0.4, 0.6
LIP_T, LIP_H, FIT = 1.05, 2.6, 0.10                     # snap lip on the long sides, sliding clearance per side
BEAD, BEAD_STRONG = 0.50, 0.60                          # snap bead height: normal base, "strong" base; the lid fits both
BEAD_L, BEAD_X, BEAD_Z = 5.4, (13.0, 37.0, 67.2), 0.55  # bead length, centres, lower edge above the seam
PULL = 0.05                                             # the groove sits this much too high, so the beads pull the lid down
TONGUE_L, SLOT, TONGUE_Z = 6.4, 0.5, UNDER - 0.2        # the beads sit on springy tongues, cut free down to TONGUE_Z
CRUSH = 0.10                                            # small ribs and tips overlap the boards by this much and give way, so nothing rattles; None = without
RIB_X = (5.18, 45.82)                                   # side ribs, between the solder pads
LED_SKIN, LED_D = 0.4, 2.6
PIN_D = 1.6                                             # access to BOOTSEL with a paper clip
MAG_D, MAG_H, MAG_SKIN, MAG_X = 10.0, 3.0, 0.6, (23.0, 68.0)   # pockets for two magnets under the boards; may stay empty
RINGS = (3.2, 6.1, 8.85, 16.94)                         # isobars around the sensor: the low
RINGS_MID = (22.0, 27.4, 32.6, 37.6)                     # between the two, measured from the sensor
RINGS_HIGH = (3.9, 7.4, 11.0, 15.6)                      # around BOOTSEL: the high
N_VENT, MOAT_RING = 3, 3                                # the innermost rings are cut through, and an arc of this ring above the moat
LINE_W, LINE_D, LINE_SIDE = 1.1, 0.5, 0.4                # engraved lines: width, depth on top, depth in the walls

z_pcb  = FLOOR + UNDER                                  # underside of both boards
z_pico = z_pcb + PICO_T
z_sens = z_pcb + SENS_T
SPLIT  = z_pico + 0.05                                  # seam: at the top of the boards, so both drop in from above
z_usb  = z_pico + USB_Z
LID_IN = z_usb + USB_SHELL[1] / 2 + TOP_AIR
TOTAL  = LID_IN + LID_T
X_DIV  = PICO_L + 0.25                                  # first divider starts here
X_DIV2 = X_DIV + DIVIDER + MOAT                         # second divider
X_SENS = X_DIV2 + DIVIDER + 0.2                         # header-side edge of the sensor board
CHIP   = (X_SENS + SENS_CHIP, 0.0)
X0, X1 = -0.1, X_SENS + SENS_L + GAP_X                  # inside, along x
YI     = PICO_W / 2 + GAP_Y                             # inside, half width
OX0, OX1, OY = X0 - WALL_USB, X1 + WALL, YI + WALL      # outside
SIZE   = (OX1 - OX0, 2 * OY, TOTAL)


def bx(x0, y0, z0, x1, y1, z1):
    return cq.Workplane("XY").box(x1 - x0, y1 - y0, z1 - z0, centered=False).translate((x0, y0, z0))


def cyl(x, y, d, z0, z1):
    return cq.Workplane("XY", origin=(x, y, z0)).circle(d / 2).extrude(z1 - z0)


def slab(inset, r, z0, z1):
    """Outline of the case, moved inwards by `inset`."""
    w = bx(OX0 + inset, -OY + inset, z0, OX1 - inset, OY - inset, z1)
    return w.edges("|Z").fillet(r) if r > 0 else w


def cavity(z0, z1, r=0.7):                                # tight corners: the Pico's are almost square
    return bx(X0, -YI, z0, X1, YI, z1).edges("|Z").fillet(r)


def both(shape):
    return shape.union(shape.mirror("XZ"))


# ------------------------------------------------------------------ isobars
def isobars():
    """A low over the sensor and a high around BOOTSEL. Returns (engraved, through) polygons."""
    import contourpy
    x, y = np.linspace(OX0 - 2, OX1 + 2, 1100), np.linspace(-OY - 2, OY + 2, 420)
    X, Y = np.meshgrid(x, y)
    low, high = np.hypot(X - CHIP[0], Y - CHIP[1]), np.hypot(X - BOOTSEL[0], Y - BOOTSEL[1])
    dist = np.hypot(CHIP[0] - BOOTSEL[0], CHIP[1] - BOOTSEL[1])
    w = np.clip((X - 24) / (54 - 24), 0, 1)
    w = w * w * (3 - 2 * w)
    f = w * low + (1 - w) * (dist - high)                # circles around each centre, blended in between
    gen = contourpy.contour_generator(X, Y, f)
    keep = box(OX0 - 1, -OY - 1, OX1 + 1, OY + 1)
    keep = keep.difference(Point(*BOOTSEL).buffer(PIN_D / 2 + 1.1 + LINE_W / 2)).difference(Point(*LED).buffer(LED_D / 2 + .8 + LINE_W / 2))
    ink, thru = [], []
    for k, r in enumerate(RINGS + RINGS_MID + tuple(dist - q for q in RINGS_HIGH)):
        for pts in gen.lines(r):
            g = LineString(pts).intersection(keep)
            for s in getattr(g, "geoms", [g]):
                if s.geom_type == "LineString" and s.length > 4:
                    ink.append(s.buffer(LINE_W / 2, quad_segs=6))
        ring = Point(*CHIP).buffer(r, quad_segs=48).exterior
        if k < N_VENT:
            spokes = [LineString([CHIP, (CHIP[0] + 40 * np.cos(np.radians(a)), 40 * np.sin(np.radians(a)))]).buffer(.8 + LINE_W / 2, cap_style=2)
                      for a in ((0, 120, 240) if k == 0 else (108, 180, 252))]
            g = ring.difference(unary_union(spokes))
            thru += [s.buffer(LINE_W / 2 + .03, quad_segs=6) for s in getattr(g, "geoms", [g])]
        if k == MOAT_RING:                              # two short arcs that lie completely above the moat
            g = ring.intersection(box(X_DIV, -6.2, X_DIV2 + DIVIDER, 6.2)).difference(box(X_DIV, -.8 - LINE_W / 2, X_DIV2 + DIVIDER, .8 + LINE_W / 2))
            thru += [s.buffer(LINE_W / 2 + .03, quad_segs=6) for s in getattr(g, "geoms", [g])]
    big = lambda g, a: [p.simplify(.008) for p in getattr(g, "geoms", [g]) if p.area > a]
    inner = box(X_DIV2 + DIVIDER + .6, -YI + 1.3, OX1 + 1, YI - 1.3).union(box(X_DIV + DIVIDER + .1, -7, X_DIV2 - .1, 7))
    return big(unary_union(ink), 2), big(unary_union(thru).intersection(inner), 1)


def prism(polys, z0, z1):
    out = []
    for p in polys:
        w = cq.Workplane("XY", origin=(0, 0, z0)).polyline(list(p.exterior.coords)[:-1]).close()
        for i in p.interiors:
            w = w.polyline(list(i.coords)[:-1]).close()
        out.append(w.extrude(z1 - z0).val())
    return cq.Workplane(obj=cq.Compound.makeCompound(out))


# ------------------------------------------------------------------ parts
def ridge(points, length):
    """The same y-z outline at all bead positions."""
    out = None
    for xc in BEAD_X:
        b = cq.Workplane("YZ", origin=(xc - length / 2, 0, 0)).polyline(points).close().extrude(length)
        out = b if out is None else out.union(b)
    return both(out)


def beads(h):
    """Snap beads: 45 degrees below, which holds the lid, and flatter above, so that it goes on more easily."""
    y, z = YI + LIP_T, SPLIT + BEAD_Z
    return ridge([(y - .01, z - .01), (y + h, z + h), (y + h, z + h + .1), (y - .01, z + .1 + 2.35 * h)], BEAD_L)


def grooves():
    """Grooves in the lid. All bead heights share the lower flank, so the lid sits without play on either base."""
    y, z, h = YI + LIP_T, SPLIT + BEAD_Z + PULL, BEAD_STRONG + .1
    return ridge([(y - .01, z - .01), (y + h, z + h), (y + h, z + h + .15), (y - .01, z + .25 + 2.35 * h)], BEAD_L + .4)


def tip(x, y, d, z_board, share=1.0):
    """Hold-down post in the lid with a small conical tip that is crushed a little when the case closes."""
    p = cyl(x, y, d, z_board + .45, LID_IN + .2)
    if CRUSH is None:
        return p
    z = z_board - share * CRUSH
    return p.union(cq.Workplane("XY", origin=(x, y, z)).circle(.25).workplane(offset=z_board + .46 - z).circle(.75).loft())


def make_base(bead=None):
    b = slab(0, R_OUT, 0, SPLIT).faces("<Z").edges().chamfer(CH_BOT).faces(">Z").edges().chamfer(CH_SEAM)
    b = b.cut(cavity(FLOOR, SPLIT + 1))
    # Pico: rests on two blocks and a tab at the USB end, a post under BOOTSEL and a low wall at the other end
    b = b.union(both(bx(X0 - .2, 4.3, FLOOR - .1, 3.6, 7.5, z_pcb))).union(bx(X0 - .2, -1.3, FLOOR - .1, 1.6, 1.3, z_pcb))
    b = b.union(cyl(*BOOTSEL, 3.0, FLOOR - .1, z_pcb))
    b = b.union(bx(PICO_L - .9, -YI - .3, FLOOR - .1, X_DIV + DIVIDER, 6.05, z_pcb))              # open at one side, where the wires pass
    for x in RIB_X:                                      # pointed ribs between the solder pads, bevelled at the top
        if CRUSH is not None:
            y = PICO_W / 2
            rib = (cq.Workplane("XY", origin=(x, 0, FLOOR)).polyline([(-.45, YI + .1), (-.45, y + .21), (-.25, y - CRUSH), (.25, y - CRUSH), (.45, y + .21), (.45, YI + .1)]).close().extrude(z_pico - .1 - FLOOR))
            bevel = cq.Workplane("YZ", origin=(x - 1, 0, 0)).polyline([(y - CRUSH - .01, z_pico - .6), (y + .25, z_pico - .05), (y - CRUSH - .01, z_pico)]).close().extrude(2)
            b = b.union(both(rib.cut(bevel)))
    # sensor: two pegs in its mounting holes, ledges under its long edges
    hx, hy = X_SENS + SENS_HOLE[0], SENS_HOLE[1]
    b = b.union(both(cyl(hx, hy, 3.8, FLOOR - .1, z_pcb).union(bx(hx, hy - 1.9, FLOOR - .1, X1 + .3, hy + 1.9, z_pcb))
                     .union(cyl(hx, hy, 1.75, z_pcb - .1, z_sens + .45).faces(">Z").edges().chamfer(.3))))
    b = b.union(both(bx(X_SENS + 2.0, SENS_W / 2 - .8, FLOOR - .1, X_SENS + 4.0, YI + .3, z_pcb)))
    # snap lip on the long sides
    lip = bx(3.0, YI, SPLIT - .6, X1 - 2.6, YI + LIP_T, SPLIT + LIP_H).faces(">Z").edges().chamfer(.3)
    b = b.union(both(lip)).union(beads(bead or BEAD))
    for x in BEAD_X:
        a, e = x - TONGUE_L / 2, x + TONGUE_L / 2
        cut = bx(a - SLOT, YI + LIP_T, TONGUE_Z, e + SLOT, YI + LIP_T + SLOT, SPLIT + .01)
        for q in (a - SLOT, e):
            cut = cut.union(bx(q, YI - .1, TONGUE_Z, q + SLOT, YI + LIP_T + SLOT, SPLIT + LIP_H + 1))
        b = b.cut(both(cut))
    for x in MAG_X:                                      # magnet pockets: sunk into the floor, with a low rim and three crush ribs
        b = b.union(cyl(x, 0, MAG_D + 3, FLOOR - .1, MAG_SKIN + MAG_H - .2))
        m = cyl(x, 0, MAG_D + .3, MAG_SKIN, MAG_SKIN + MAG_H + .1)
        for a in (90, 210, 330):
            u, q = np.radians(a), MAG_D / 2 + .5
            m = m.cut(cyl(x + q * np.cos(u), q * np.sin(u), 1.2, 0, MAG_SKIN + MAG_H + 1))
        b = b.cut(m)
    b = b.cut(bx(OX0 - 1, -USB_SHELL[0] / 2 - USB_LIP - .2, z_pico - USB_LIP - .15, X0 + .01, USB_SHELL[0] / 2 + USB_LIP + .2, SPLIT + 1))      # room for the flared mouth of the socket
    # pry slot at the sensor end
    return b.cut(bx(OX1 - 1.0, -4, SPLIT - 1.0, OX1 + 1, 4, SPLIT + .01))


def make_lid(engrave=True):
    body = slab(0, R_OUT, SPLIT, TOTAL).faces(">Z").edges().chamfer(CH_TOP)
    d = body.faces("<Z").edges().chamfer(CH_SEAM)
    d = d.cut(cavity(SPLIT - 1, LID_IN))
    zs = SPLIT + LIP_H + .2
    d = d.cut(both(bx(2.7, YI - .5, SPLIT - 1, X1 - 2.3, YI + LIP_T + FIT, zs)))
    d = d.cut(grooves())
    # two dividers with a layer of air between them; the first one also stops the Pico along x
    for x in (X_DIV, X_DIV2):
        d = d.union(bx(x, -YI + .2, z_pcb + .35, x + DIVIDER, YI - .2, LID_IN + .2))
        d = d.union(both(bx(x, YI - .3, zs + .1, x + DIVIDER, YI + .3, LID_IN + .2)))
    if CRUSH is not None:                                # two wedges push the Pico against the wall at the USB end
        x = PICO_L - 2 * CRUSH                           # the first 0.1 mm closes the gap at that wall
        d = d.union(both(cq.Workplane("XZ", origin=(0, 8.3, 0)).polyline([(X_DIV + .1, z_pcb + .35), (X_DIV, z_pcb + .35), (x, z_pico - .2), (x, z_pico + .3), (X_DIV, z_pico + 1), (X_DIV + .1, z_pico + 1)]).close().extrude(.8)))
    # hold-down posts: four at the ends of the Pico, right above its supports, and two on the free edges of the sensor board
    d = d.union(both(tip(.55, 5.7, 1.8, z_pico))).union(both(tip(PICO_L - .5, 4.6, 1.8, z_pico)))
    d = d.union(both(tip(X_SENS + 7.2, SENS_W / 2 - 1.1, 2.2, z_sens, .5)))
    # USB socket: open at the bottom, so the lid goes straight down over it
    w, h = USB_SHELL[0] / 2 + USB_LIP + .25, z_usb + USB_SHELL[1] / 2 + USB_LIP + .2
    d = d.cut(bx(OX0 - 1, -w, SPLIT - 1, X0 + .6, w, h).edges("|X and >Z").fillet(.7))
    x, y = BOOTSEL
    d = d.cut(cyl(x, y, PIN_D, LID_IN - 1, TOTAL + 1))
    d = d.cut(cq.Workplane("XY", origin=(x, y, TOTAL - .35)).circle(PIN_D / 2).workplane(offset=.36).circle(PIN_D / 2 + .36).loft())
    x, y = LED
    d = d.cut(cyl(x, y, LED_D, LID_IN - 1, TOTAL - LED_SKIN + (1 if LED_SKIN == 0 else 0)))
    d = d.cut(cyl(*CHIP, 2.6, LID_IN - 1, TOTAL + 1))
    if engrave:
        ink, thru = isobars()
        # a shell of even thickness carries the lines over the edge and down the walls
        core = slab(LINE_SIDE, R_OUT - LINE_SIDE, SPLIT - 1, TOTAL - LINE_D).faces(">Z").edges().chamfer(CH_TOP - .2)
        shell = slab(-1, R_OUT + 1, SPLIT + .9, TOTAL + 1).cut(core)
        d = d.cut(prism(ink, SPLIT, TOTAL + 2).intersect(shell))
        vents = prism(thru, SPLIT + .9, TOTAL + 1)
        d = d.cut(vents.intersect(bx(OX0, -OY, LID_IN - .01, OX1 + 1, OY, TOTAL + 2)))                       # through the lid ...
        d = d.cut(vents.intersect(both(bx(X1 - .4, 2.9, 0, OX1 + 1, OY, LID_IN + .1))))                      # ... and down the end wall
    return d


def for_print(lid):
    return lid.rotate((0, 0, 0), (1, 0, 0), 180).translate((0, 0, TOTAL))


def export_parts(root):
    """Write stl/ (print orientation) and step/ (assembled) below `root`."""
    root = pathlib.Path(root)
    (root / "stl").mkdir(parents=True, exist_ok=True)
    (root / "step").mkdir(exist_ok=True)
    base, lid = make_base(), make_lid()
    for name, shape in (("base", base), ("base_strong", make_base(BEAD_STRONG)), ("lid", for_print(lid))):
        cq.exporters.export(shape, str(root / "stl" / f"isobar_milli_{name}.stl"), tolerance=.015, angularTolerance=.15)
    a = cq.Assembly(name="isobar_milli")
    a.add(base, name="base", color=cq.Color(.02, .02, .021))
    a.add(lid, name="lid", color=cq.Color(.38, .84, .11))
    a.export(str(root / "step" / "isobar_milli.step"), write_pcurves=False)


if __name__ == "__main__":
    export_parts(sys.argv[1] if len(sys.argv) > 1 else pathlib.Path(__file__).resolve().parent)
    print(f"outer {SIZE[0]:.1f} x {SIZE[1]:.1f} x {SIZE[2]:.1f} mm")
