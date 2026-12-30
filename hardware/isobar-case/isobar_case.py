"""
Isobar case - Raspberry Pi Pico + DFRobot Fermion BMP581 (SEN0667) on a 5 x 7 cm
perfboard (24 x 18 holes, lettered A-X, solder pads along both short edges).

    pip install -r tools/requirements.txt
    python isobar_case.py            # writes stl/ (print orientation) and step/ only
    python tools/build.py            # the full chain: parts, fit check, figures, readmes

Screws: M2 heat-set inserts in the lid (ruthex RX-M2x4), M2 x 12 countersunk from below,
or M2 x 16 when the optional wall plate is fitted. The snap fit also works without screws.

Coordinates [mm]: origin = lower-left corner of the perfboard, component side up,
x along the 70 mm edge (24 holes = A..X), y along the 50 mm edge (18 holes, counted
from the edge printed "5X7CM"), USB at x = 0 (the A end),
z = 0 is the table.
"""
import pathlib
import sys

import numpy as np
import cadquery as cq
import contourpy
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union

# ------------------------------------------------------------------ boards
PCB_L, PCB_W, PCB_T = 70.0, 50.0, 1.6
PITCH, GRID0 = 2.54, (5.79, 3.41)          # first hole of the 24 x 18 grid
HOLE = (2.0, 2.0)                          # corner hole from the board edges (dia 2.7)
def hole(col, row):                        # 1-based perfboard hole -> xy
    return GRID0[0] + PITCH * (col - 1), GRID0[1] + PITCH * (row - 1)

PICO_COL, PICO_ROW = 1, 2                  # pin 1 (rows used: 2 and 9)
SENS_COL, SENS_ROW = 17, 12                # first pin of the 7-pin sensor header
HEADER_H = 8.5 + 2.5                       # female housing + male plastic
PICO_T, PICO_USB_Z = 1.0, 1.35             # pcb, connector centre above pcb top
PICO_XY = (hole(PICO_COL, PICO_ROW)[0] - 1.37, hole(PICO_COL, PICO_ROW)[1] - 1.61)
BOOTSEL = (PICO_XY[0] + 12.0, PICO_XY[1] + 7.0)     # from the official mechanical drawing
LED     = (PICO_XY[0] + 4.8, PICO_XY[1] + 4.8)
SENS_CHIP = 11.56                          # header row to pressure sensor chip
SENS_C = (hole(SENS_COL + 3, SENS_ROW)[0], hole(SENS_COL, SENS_ROW)[1] + SENS_CHIP)

# ------------------------------------------------------------------ case
CLR      = 0.4                             # board edge to wall
WALL     = 2.8
FLOOR    = 2.0
UNDER    = 4.0                             # room for solder joints and wires
SPLIT    = 9.0                             # seam height
LID_IN   = 26.0                            # inside of the lid
LID_T    = 2.4
R_OUT    = 6.0
CH_TOP, CH_SEAM, CH_BOT = 2.0, 0.6, 0.8
LIP_H, LIP_T, FIT = 4.0, 1.3, 0.15         # snap lip, sliding clearance per side
BEAD, BEAD_L = 0.60, 18.0                  # snap bead height / length (PETG; PLA: 0.40, 12). First print: 0.50, too weak
GROOVE = 0.62                              # depth of the grooves in the lid; unchanged, so lids from the first print still fit
USB_W, USB_H = 13.0, 8.2                   # opening for the plug body
BOOT_D   = 3.6
SCREW_D, HEAD_D, HEAD_DEPTH = 2.4, 4.4, 3.0
INS_D, INS_L, INS_WALL = 3.2, 4.0, 1.3     # M2 heat-set insert: bore, length, min. wall
INS_Z    = SPLIT + 0.2                     # insert face, just above the seam
# optional wall plate
PLATE_T, PLATE_IN = 4.0, 1.6               # thickness, inset from the case outline
MAG_D, MAG_H, MAG_SKIN = 10.0, 3.0, 0.6    # disc magnets behind a thin skin
MAG_XY   = [(11, 9), (11, 41), (59, 9), (59, 41)]
KEY_X, KEY_TRAVEL, KEY_Y = 36.0, 10.0, (10.0, 40.0)          # hangs with USB pointing down
KEY_HEAD, KEY_SHANK, KEY_LIP = 8.6, 4.3, 1.5
LINE_W, LINE_D = 1.35, 0.6                 # isobars: width, engraving depth
RING_L, RING_H, N_LINES = 5.0, 4.0, 11     # innermost ring radius at low / high, intervals (odd!)
LED_BORE, LED_TUBE, LED_END = 3.0, 5.0, 23.2   # light shaft over the onboard LED: bore, outside, lower end z
LED_SKIN = 0.4                             # glows through 2 layers of light PETG; 0 = open bore (3 mm light pipe)

# optional lid with a 1.3" SH1106 OLED (I2C, 4 pins), header side towards y = 50
OLED_PCB    = (35.4, 33.5, 1.2)            # board
OLED_GLASS  = (34.5, 23.0, 1.4)            # panel, centred on the board
OLED_VIEW   = (31.4, 16.7)                 # window at the glass (active area 29.42 x 14.70 + 1 mm all round)
OLED_UP     = 2.05                         # active area sits this far above the board centre
OLED_HOLES  = (30.4, 28.5)                 # spacing of the 3 mm holes
OLED_XY     = (22.7, 31.05)                # board centre
OLED_RAISE  = 5.0                          # extra lid height: leaves room for jumper plugs behind the display
OLED_GAP    = 0.2                          # air between glass and lid
OLED_PILOT  = (1.7, 2.8)                   # M2 x 4 cuts its own thread: diameter, depth

z_pcb  = FLOOR + UNDER                     # underside of the perfboard
z_top  = z_pcb + PCB_T
z_pico = z_top + HEADER_H + PICO_T         # top face of the Pico
z_usb  = z_pico + PICO_USB_Z
TOTAL  = LID_IN + LID_T
OFF    = CLR + WALL
CORNERS = [(x, y) for x in (0, 1) for y in (0, 1)]


def rrect(off, r, z0, h):
    """Board outline grown by `off`, corner radius r, from z0 upwards by h."""
    w = (cq.Workplane("XY", origin=(PCB_L / 2, PCB_W / 2, z0))
         .rect(PCB_L + 2 * off, PCB_W + 2 * off).extrude(h))
    return w.edges("|Z").fillet(r) if r else w


def bx(x0, y0, z0, x1, y1, z1):
    return cq.Workplane("XY").box(x1 - x0, y1 - y0, z1 - z0, centered=False).translate((x0, y0, z0))


def at_corner(solid, cx, cy):
    """Mirror something modelled at the (0,0) board corner to corner (cx,cy)."""
    if cx: solid = solid.mirror("YZ", (PCB_L / 2, 0, 0))
    if cy: solid = solid.mirror("XZ", (0, PCB_W / 2, 0))
    return solid


# ------------------------------------------------------------------ isobars
def oled_window(grow=0.0):
    """Visible opening on the outside of the OLED lid, grown by `grow`."""
    a, b = (v / 2 + LID_T - 0.6 + grow for v in OLED_VIEW)
    x, y = OLED_XY[0], OLED_XY[1] + OLED_UP
    return box(x - a, y - b, x + a, y + b)


def isobars(oled=False):
    """Low over the sensor, high over BOOTSEL. Returns (engraved, through) polygons."""
    L, H = np.array(SENS_C), np.array(BOOTSEL)
    K = np.hypot(*(L - H))
    x = np.linspace(-6, 76, 660); y = np.linspace(-6, 56, 500)
    X, Y = np.meshgrid(x, y)
    # gentle warp that vanishes at both centres
    dl0, dh0 = np.hypot(X - L[0], Y - L[1]), np.hypot(X - H[0], Y - H[1])
    fade = (1 - np.exp(-(dl0 / 13) ** 2)) * (1 - np.exp(-(dh0 / 11) ** 2))
    Xw = X + fade * 1.7 * np.sin(Y / 8.5 + 0.6)
    Yw = Y + fade * 1.7 * np.sin(X / 10.0 + 1.9)
    dl, dh = np.hypot(Xw - L[0], Yw - L[1]), np.hypot(Xw - H[0], Yw - H[1])
    w = 1 / (1 + np.exp((dl - dh) / 9.0))
    f = w * dl + (1 - w) * (K - dh)
    gen = contourpy.contour_generator(X, Y, f)

    frame = Polygon([(-OFF, -OFF), (PCB_L + OFF, -OFF), (PCB_L + OFF, PCB_W + OFF), (-OFF, PCB_W + OFF)])
    frame = frame.buffer(-(CH_TOP + 2.4 + LINE_W / 2) - 3).buffer(3)
    keep = frame.difference(Point(*H).buffer(3)).difference(Point(*L).buffer(4))
    keep = keep.difference(Point(*LED).buffer(LED_BORE / 2 + 0.9 + LINE_W / 2))      # the LED dot sits in a gap of a ring
    if oled:                                                     # the display is an inset in the map
        keep = keep.difference(oled_window(0.4).buffer(1.4 + LINE_W / 2))
    step = (K - RING_L - RING_H) / N_LINES
    lines = []
    for k in range(-6, 24):
        for pts in gen.lines(RING_L + step * k):
            if len(pts) < 8: continue
            g = LineString(pts).intersection(keep)
            for s in getattr(g, "geoms", [g]):
                if s.geom_type == "LineString" and s.length > 5: lines.append(s)
    ink = unary_union([s.buffer(LINE_W / 2, quad_segs=6) for s in lines])

    # vents: only over the sensor bay, away from baffle, walls and corner post
    bay = box(OLED_XY[0] + 20.3 if oled else SENS_C[0] - 16.5, 28.9, PCB_L - 0.6, PCB_W - 0.6).intersection(Point(*L).buffer(15.0))
    bay = bay.difference(Point(PCB_L - HOLE[0], PCB_W - HOLE[1]).buffer(4.2))
    for a in (38, 128, 218, 308):          # bridges that carry the rings
        d = np.array([np.cos(np.radians(a)), np.sin(np.radians(a))])
        bay = bay.difference(LineString([L, L + 30 * d]).buffer(0.95, cap_style=2))
    thru = unary_union([s.intersection(bay.buffer(-LINE_W / 2)) for s in lines]).buffer(LINE_W / 2, quad_segs=6)
    big = lambda g, a: [p.simplify(0.012) for p in getattr(g, "geoms", [g]) if p.area > a]
    return big(ink, 3), big(thru, 5) + [Point(*L).buffer(BOOT_D / 2, quad_segs=16)]


def prism(polys, z0, h):
    out = []
    for p in polys:
        w = cq.Workplane("XY", origin=(0, 0, z0)).polyline(list(p.exterior.coords)[:-1]).close()
        for i in p.interiors:
            w = w.polyline(list(i.coords)[:-1]).close()
        out.append(w.extrude(h).val())
    return cq.Workplane(obj=cq.Compound.makeCompound(out))


# ------------------------------------------------------------------ parts
def snap_beads(h, extra=0.0):
    """Triangular beads on the outer faces of the long-side lips."""
    y0, zc = -CLR - LIP_T, SPLIT + 2.2
    hw = h + 0.15
    out = None
    for xc in (PCB_L * 0.27, PCB_L * 0.73):
        b = (cq.Workplane("YZ", origin=(xc - BEAD_L / 2 - extra, 0, 0))
             .polyline([(y0 + .01, zc - hw), (y0 - h, zc - .1), (y0 - h, zc + .1), (y0 + .01, zc + hw)])
             .close().extrude(BEAD_L + 2 * extra))
        b = b.union(b.mirror("XZ", (0, PCB_W / 2, 0)))
        out = b if out is None else out.union(b)
    return out


def make_base():
    b = rrect(OFF, R_OUT, 0, SPLIT).faces("<Z").edges().chamfer(CH_BOT)
    b = b.faces(">Z").edges().chamfer(CH_SEAM)
    b = b.cut(rrect(CLR, R_OUT - WALL, FLOOR, UNDER + 0.01))
    b = b.cut(rrect(CLR, 0, z_pcb, 20))                          # square pocket for the board
    for c in CORNERS:                                            # relief for sharp pcb corners
        b = b.cut(at_corner(cq.Workplane("XY", origin=(-.25, -.25, z_pcb)).circle(.55).extrude(9), *c))
    # corner bosses and ledges on the long edges (the short edges carry solder pads)
    boss = (cq.Workplane("XY", origin=(HOLE[0], HOLE[1], FLOOR)).circle(2.4).extrude(UNDER)
            .union(bx(-1, -1, FLOOR, HOLE[0], HOLE[1] + 2.4, z_pcb))
            .union(bx(-1, -1, FLOOR, HOLE[0] + 2.4, HOLE[1], z_pcb)))
    for c in CORNERS: b = b.union(at_corner(boss, *c))
    for x in (PCB_L * .3, PCB_L * .7):
        b = b.union(bx(x - 4, -1, FLOOR, x + 4, 1.5, z_pcb)).union(bx(x - 4, PCB_W - 1.5, FLOOR, x + 4, PCB_W + 1, z_pcb))
    # snap lip on the straight runs
    i, o = CLR, CLR + LIP_T
    lip = bx(8, -o, SPLIT - 1, PCB_L - 8, -i, SPLIT + LIP_H).union(bx(8, PCB_W + i, SPLIT - 1, PCB_L - 8, PCB_W + o, SPLIT + LIP_H))
    lip = lip.union(bx(-o, 8, SPLIT - 1, -i, PCB_W - 8, SPLIT + LIP_H)).union(bx(PCB_L + i, 8, SPLIT - 1, PCB_L + o, PCB_W - 8, SPLIT + LIP_H))
    lip = lip.faces(">Z").edges().chamfer(0.4)
    b = b.union(lip).union(snap_beads(BEAD))
    # optional screws from below: 45 deg countersink prints without support
    s = (cq.Workplane("XY").circle(HEAD_D / 2).extrude(HEAD_DEPTH - 1)
         .union(cq.Workplane("XY", origin=(0, 0, HEAD_DEPTH - 1)).circle(HEAD_D / 2).workplane(offset=1).circle(SCREW_D / 2).loft())
         .union(cq.Workplane("XY").circle(SCREW_D / 2).extrude(z_pcb + 1)).translate((HOLE[0], HOLE[1], 0)))
    for c in CORNERS: b = b.cut(at_corner(s, *c))
    # pry slot opposite the USB port
    return b.cut(bx(PCB_L + OFF - 1.3, PCB_W / 2 - 6, SPLIT - 1.5, PCB_L + OFF + 1, PCB_W / 2 + 6, SPLIT + .01))


def slot_row(n, pitch, c, sig, zc, hmax=9.6, hmin=2.6, w=1.7):
    """(position, height) of side vents: a pressure pulse centred on c."""
    return [(c + (k - (n - 1) / 2) * pitch, hmin + (hmax - hmin) * np.exp(-(((k - (n - 1) / 2) * pitch) / sig) ** 2), w, zc)
            for k in range(n)]


def oled_corners():
    return [(OLED_XY[0] + i * OLED_HOLES[0] / 2, OLED_XY[1] + j * OLED_HOLES[1] / 2) for i in (-1, 1) for j in (-1, 1)]


def make_lid(engrave=True, oled=False):
    rise = OLED_RAISE if oled else 0
    lid_in, total = LID_IN + rise, TOTAL + rise
    d = rrect(OFF, R_OUT, SPLIT, total - SPLIT).faces(">Z").edges().chamfer(CH_TOP)
    d = d.faces("<Z").edges().chamfer(CH_SEAM)
    skin = CLR + LIP_T + FIT
    z_step = SPLIT + LIP_H + 0.3
    d = d.cut(rrect(skin, R_OUT - (OFF - skin), SPLIT - 1, z_step - SPLIT + 1))
    d = d.cut(rrect(CLR, R_OUT - WALL, z_step - 1, lid_in - z_step + 1))
    d = d.cut(snap_beads(GROOVE, 0.12).translate((0, 0, 0.05)))
    # corner posts with heat-set inserts; the block merges with the lid skin
    r, hx, hy, top = INS_D / 2 + INS_WALL, HOLE[0], HOLE[1], lid_in + .5
    cyl = lambda rad, z0, z1: cq.Workplane("XY", origin=(hx, hy, z0)).circle(rad).extrude(z1 - z0)
    zt = INS_Z + INS_L + 2.0
    p = (cyl(r, INS_Z, zt).union(cq.Workplane("XY", origin=(hx, hy, zt)).circle(r).workplane(offset=.5).circle(r - .5).loft())
         .union(cyl(r - .5, zt + .5, top)))
    for rr, a, b in ((r, INS_Z, zt), (r - .5, zt, top)):
        p = p.union(bx(-OFF, -OFF, a, hx, hy + rr, b)).union(bx(-OFF, -OFF, a, hx + rr, hy, b))
    p = p.intersect(rrect(OFF - .6, R_OUT - .6, SPLIT, total - SPLIT - 1))
    p = p.cut(cyl(INS_D / 2, INS_Z - 1, INS_Z + INS_L + 1.0)).cut(cyl(1.2, INS_Z, INS_Z + INS_L + 5.0))
    p = p.cut(cq.Workplane("XY", origin=(hx, hy, INS_Z)).circle(INS_D / 2 + .3).workplane(offset=.3).circle(INS_D / 2).loft())
    # nose that holds the board down, clear of the insert bore and of the edge pads
    a0, a1, far = np.radians(-20), np.radians(65), 9
    sector = (cq.Workplane("XY", origin=(0, 0, z_top)).polyline([(hx, hy), (hx + far * np.cos(a0), hy + far * np.sin(a0)),
              (hx + far, hy + far), (hx + far * np.cos(a1), hy + far * np.sin(a1))]).close().extrude(9))
    p = p.union(cyl(r, z_top + .15, INS_Z + .01).cut(cyl(INS_D / 2 + .45, 0, 20)).intersect(sector))
    for c in CORNERS: d = d.union(at_corner(p, *c))
    # baffle between Pico and sensor bay
    x0 = OLED_XY[0] + 18.3 if oled else SENS_C[0] - 18
    d = d.union(bx(x0, 26.6, z_top + 4.4, PCB_L + CLR - .25, 27.8, lid_in + .5)
                .cut(bx(PCB_L - 6, 20, 0, PCB_L + 5, 30, z_step + .01)))
    # USB opening with a small bezel
    yc = PICO_XY[1] + 10.5
    usb = (cq.Workplane("YZ", origin=(-OFF - .01, yc, z_usb)).sketch().rect(USB_W, USB_H).vertices().fillet(2.4).finalize().extrude(OFF + 1)
           .union(cq.Workplane("YZ", origin=(-OFF - .01, yc, z_usb)).sketch().rect(USB_W + 1.2, USB_H + 1.2).vertices().fillet(3.0).finalize().extrude(.6, taper=45)))
    d = d.cut(usb)
    # BOOTSEL access
    d = d.cut(cq.Workplane("XY", origin=(*BOOTSEL, lid_in - 1)).circle(BOOT_D / 2).extrude(LID_T + 2))
    d = d.cut(cq.Workplane("XY", origin=(*BOOTSEL, total - .6)).circle(BOOT_D / 2).workplane(offset=.61).circle(BOOT_D / 2 + .6).loft())
    # light shaft for the onboard LED, closed by a thin skin on the visible side
    cx = lambda dia, z0, z1: cq.Workplane("XY", origin=(*LED, z0)).circle(dia / 2).extrude(z1 - z0)
    d = d.union(cx(LED_TUBE, LED_END, lid_in + .5)).cut(cx(LED_BORE, LED_END - 1, total - LED_SKIN + (1 if LED_SKIN == 0 else 0)))
    if oled:
        d = d.union(bx(x0, 27, z_top + 4.4, x0 + 1.2, PCB_W - .4, lid_in + .5))        # second baffle: closes the bay towards the display
        ox, oy, h = *OLED_XY, OLED_GLASS[2] + OLED_GAP
        at = cq.Workplane("XY", origin=(0, 0, lid_in - h)).pushPoints(oled_corners())
        d = d.union(at.circle(2.4).extrude(h + .5)).cut(at.circle(OLED_PILOT[0] / 2).extrude(OLED_PILOT[1]))
        w = cq.Workplane("XY", origin=(ox, oy + OLED_UP, lid_in - 1)).rect(*OLED_VIEW).extrude(1.6)           # 0.6 mm land, then 45 deg outwards
        a, b, k = *OLED_VIEW, LID_T - .6 + .5
        w = w.union(cq.Workplane("XY", origin=(ox, oy + OLED_UP, lid_in + .6)).rect(a, b).workplane(offset=k).rect(a + 2 * k, b + 2 * k).loft())
        d = d.cut(w)
    # side vents
    zc = 19.6 + rise / 2
    def vert(wp, y0, row, depth):
        out = None
        for u, h, w, z in row:
            s = wp(u, z).slot2D(h, w, 90).extrude(depth)
            out = s if out is None else out.union(s)
        return out
    d = d.cut(vert(lambda u, z: cq.Workplane("XZ", origin=(u, PCB_W + OFF + 1, z)), 0, slot_row(9, 3.5, SENS_C[0] - 1, 8.5, zc), WALL + 1.6))
    d = d.cut(vert(lambda u, z: cq.Workplane("XZ", origin=(u, 1 - CLR, z)), 0, slot_row(9, 3.5, PICO_XY[0] + 25.5, 8.5, zc), WALL + 3))
    d = d.cut(vert(lambda u, z: cq.Workplane("YZ", origin=(PCB_L + CLR - .6, u, z)), 0, slot_row(5, 3.5, 37.15, 6.5, zc), WALL + 3))
    if engrave:
        ink, thru = isobars(oled)
        d = d.cut(prism(ink, total - LINE_D, 2)).cut(prism(thru, lid_in - .5, LID_T + 2))
    return d


def make_plate():
    """Optional back plate: two keyholes and four hidden magnets, held by the case screws."""
    off, z0 = OFF - PLATE_IN, -PLATE_T
    p = rrect(off, R_OUT - PLATE_IN, z0, PLATE_T).faces("<Z").edges().chamfer(0.5)
    s = (cq.Workplane("XY", origin=(HOLE[0], HOLE[1], z0)).circle(HEAD_D / 2).extrude(1.4)
         .union(cq.Workplane("XY", origin=(HOLE[0], HOLE[1], z0 + 1.4)).circle(HEAD_D / 2).workplane(offset=1).circle(SCREW_D / 2).loft())
         .union(cq.Workplane("XY", origin=(HOLE[0], HOLE[1], z0)).circle(SCREW_D / 2).extrude(9)))
    for c in CORNERS: p = p.cut(at_corner(s, *c))
    for x, y in MAG_XY:
        m = cq.Workplane("XY", origin=(x, y, z0 + MAG_SKIN)).circle(MAG_D / 2 + .15).extrude(9)
        for a in (90, 210, 330):           # crush ribs keep the magnet from rattling
            u, q = np.radians(a), MAG_D / 2 + .5
            m = m.cut(cq.Workplane("XY", origin=(x + q * np.cos(u), y + q * np.sin(u), z0 + MAG_SKIN)).circle(.6).extrude(9))
        p = p.cut(m)
    for y in KEY_Y:
        def slot(w, z):
            return (cq.Workplane("XY", origin=(KEY_X, y, z)).circle(w / 2).extrude(9)
                    .union(cq.Workplane("XY", origin=(KEY_X + KEY_TRAVEL, y, z)).circle(w / 2).extrude(9))
                    .union(bx(KEY_X, y - w / 2, z, KEY_X + KEY_TRAVEL, y + w / 2, z + 9)))
        p = p.cut(slot(KEY_SHANK, z0 - 1)).cut(slot(KEY_HEAD, z0 + KEY_LIP))
        p = p.cut(cq.Workplane("XY", origin=(KEY_X, y, z0 - 1)).circle(KEY_HEAD / 2).extrude(9))
    return p


def make_oled_test():
    """Only the display area of the OLED lid, to try the module before printing the whole lid."""
    x, y = OLED_XY
    d = make_lid(engrave=False, oled=True)
    return d.intersect(bx(x - 18.2, y - 17.2, LID_IN + OLED_RAISE - 3, x + 18.2, y + 17.2, TOTAL + OLED_RAISE))


def lid_for_print(d, oled=False):
    return d.rotate((0, PCB_W / 2, 0), (1, PCB_W / 2, 0), 180).translate((0, 0, TOTAL + (OLED_RAISE if oled else 0)))


def export_parts(root):
    """Write stl/ (print orientation) and step/ (assembled) below `root`."""
    root = pathlib.Path(root)
    (root / "stl").mkdir(parents=True, exist_ok=True)
    (root / "step").mkdir(exist_ok=True)
    base, lid, plate, oled = make_base(), make_lid(), make_plate(), make_lid(oled=True)
    for name, shape in (("base", base), ("lid", lid_for_print(lid)), ("wall_plate", plate.translate((0, 0, PLATE_T))),
                        ("lid_oled", lid_for_print(oled, True)), ("oled_test", lid_for_print(make_oled_test(), True))):
        cq.exporters.export(shape, str(root / "stl" / f"isobar_case_{name}.stl"), tolerance=.02, angularTolerance=.15)
    for name, top in (("isobar_case", lid), ("isobar_case_oled", oled)):
        a = cq.Assembly(name=name)
        a.add(plate, name="wall_plate", color=cq.Color(.05, .3, .35))
        a.add(base, name="base", color=cq.Color(.05, .3, .35))
        a.add(top, name="lid", color=cq.Color(.92, .91, .88))
        a.export(str(root / "step" / f"{name}.step"), write_pcurves=False)


if __name__ == "__main__":
    export_parts(sys.argv[1] if len(sys.argv) > 1 else pathlib.Path(__file__).resolve().parent)
    print(f"OLED lid: {TOTAL + OLED_RAISE:.1f} mm high instead of {TOTAL:.1f} mm")
    print(f"outer {PCB_L + 2 * OFF:.1f} x {PCB_W + 2 * OFF:.1f} x {TOTAL:.1f} mm (+{PLATE_T:.0f} mm with wall plate)")
