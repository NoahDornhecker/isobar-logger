"""Nominal mock-up of everything inside the case, for the fit check and the figures.

Sources of the dimensions are listed in the README, section "Where the dimensions come from".
"""
import pathlib
import sys

import cadquery as cq

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import isobar_case as c  # noqa: E402
from isobar_case import bx, hole  # noqa: E402

COLS, ROWS = range(1, 25), range(1, 19)


def _at(z):
    return cq.Workplane("XY", origin=(0, 0, z))


def _compound(solids):
    return cq.Workplane(obj=cq.Compound.makeCompound(solids))


def _join(shapes):
    out = shapes[0]
    for s in shapes[1:]:
        out = out.union(s)
    return out


def _header(col, row, n):
    """Female 8.5 mm socket on the perfboard plus the male header plugged into it."""
    x, y = hole(col, row)
    x0, x1 = x - 1.27, x - 1.27 + n * 2.54
    pins = [(x + 2.54 * i, y) for i in range(n)]
    female = bx(x0, y - 1.27, c.z_top, x1, y + 1.27, c.z_top + 8.5)
    male = bx(x0, y - 1.27, c.z_top + 8.5, x1, y + 1.27, c.z_top + 11)
    tips = _at(c.z_top + 11).pushPoints(pins).rect(.64, .64).extrude(3.0)
    tails = _at(c.z_pcb - 1.6).pushPoints(pins).rect(.64, .64).extrude(1.6)
    return female, male, tips, tails


def parts():
    p = {}
    grid = [hole(i, j) for i in COLS for j in ROWS]
    hx, hy = c.HOLE
    corner = [(x, y) for x in (hx, c.PCB_L - hx) for y in (hy, c.PCB_W - hy)]
    p["perf"] = (bx(0, 0, c.z_pcb, c.PCB_L, c.PCB_W, c.z_top)
                 .cut(_at(c.z_pcb - 1).pushPoints(corner).circle(1.35).extrude(4))
                 .cut(_at(c.z_pcb - 1).pushPoints(grid).circle(.5).extrude(4)))

    hdr = [_header(c.PICO_COL, c.PICO_ROW, 20), _header(c.PICO_COL, c.PICO_ROW + 7, 20), _header(c.SENS_COL, c.SENS_ROW, 7)]
    p["female"] = _join([h[0] for h in hdr])
    p["male"] = _join([h[1] for h in hdr])
    p["pins"] = _join([h[2] for h in hdr] + [h[3] for h in hdr])

    # Raspberry Pi Pico, USB towards -x
    (x, y), z = c.PICO_XY, c.z_pico
    p["pico"] = bx(x, y, z - 1, x + 51, y + 21, z)
    p["usb"] = bx(x - 1.3, y + 6.75, z, x + 4.6, y + 14.25, z + 2.74)
    p["chip"] = bx(x + 21.5, y + 7, z, x + 28.5, y + 14, z + .9)
    bx0, by0 = c.BOOTSEL
    p["boot"] = (bx(bx0 - 2.2, by0 - 1.7, z, bx0 + 2.2, by0 + 1.7, z + 1.4)
                 .union(_at(z + 1.4).center(bx0, by0).circle(1.35).extrude(.6)))
    p["led"] = bx(c.LED[0] - .4, c.LED[1] - .8, z, c.LED[0] + .4, c.LED[1] + .8, z + .5)
    p["plug"] = bx(-24, y + 10.5 - 5.9, c.z_usb - 3.7, x - 1.9, y + 10.5 + 5.9, c.z_usb + 3.7).edges("|X").fillet(1.6)

    # DFRobot Fermion BMP581 (SEN0667), header row towards the Pico
    sx, sy = hole(c.SENS_COL, c.SENS_ROW)
    x0, y0 = sx + 7.62 - 9.5, sy - 1.68
    holes = [(x0 + 2.5, y0 + 13.5), (x0 + 16.5, y0 + 13.5)]
    p["sensor"] = bx(x0, y0, z - 1, x0 + 19, y0 + 16, z).edges("|Z").fillet(1.4).cut(_at(z - 2).pushPoints(holes).circle(1).extrude(3))
    p["ring"] = _at(z).pushPoints(holes).circle(2).circle(1).extrude(.04)
    p["bmp"] = bx(c.SENS_C[0] - 1, c.SENS_C[1] - 1, z, c.SENS_C[0] + 1, c.SENS_C[1] + 1, z + .8)
    p["smd"] = _join([bx(x0 + a, y0 + b, z, x0 + d, y0 + e, z + h) for a, b, d, e, h in
                      ((3.2, 7.05, 5.9, 8.1, .8), (12.8, 7.8, 13.8, 8.4, .4), (12.8, 10.3, 13.8, 10.9, .4), (7.1, 12.7, 7.6, 13.7, .4))])

    # tinned pads and silkscreen of the actual perfboard
    v = []
    edge = [(px, hole(1, j)[1]) for px in (1.85, c.PCB_L - 1.85) for j in range(2, 18)]
    for z0 in (c.z_top, c.z_pcb - .04):
        v += _at(z0).pushPoints(grid).circle(1.0).circle(.5).extrude(.04, combine=False).solids().vals()
        v += _at(z0).pushPoints(edge).slot2D(2.95, 2.05, 0).extrude(.04, combine=False).solids().vals()
    p["pads"] = _compound(v)
    t = []
    for i in COLS:
        for ty in (48.75, 1.3):
            if ty > 5 or chr(64 + i) not in "KLMN":
                t += _at(c.z_top).center(hole(i, 1)[0], ty).text(chr(64 + i), 1.5, .03).solids().vals()
    t += _at(c.z_top).center((hole(11, 1)[0] + hole(14, 1)[0]) / 2, 1.3).text("5X7CM", 1.9, .03).solids().vals()
    p["silk"] = _compound(t)

    # space reserved for solder joints and wires under the board (not a real part)
    p["wiring"] = bx(4.6, 2.2, c.z_pcb - 3, 65.4, 47.8, c.z_pcb - .01)
    return p


def oled():
    """1.3" SH1106 module in the OLED lid, its screws and a jumper plug on the header."""
    x, y = c.OLED_XY
    z = c.LID_IN + c.OLED_RAISE - c.OLED_GAP                     # front of the glass
    (w, h, t), (gw, gh, gt) = c.OLED_PCB, c.OLED_GLASS
    zb = z - gt - t                                              # back of the board
    pins = [(x + 2.54 * (i - 1.5), y + h / 2 - 2.0) for i in range(4)]
    px, py = x - 5.08, pins[0][1] - 1.27
    screws = _at(zb - 1.3).pushPoints(c.oled_corners()).circle(2.0).extrude(1.3)
    screws = screws.union(_at(zb).pushPoints(c.oled_corners()).circle(.98).extrude(2.7 + t))
    return {
        "oled_pcb": bx(x - w / 2, y - h / 2, zb, x + w / 2, y + h / 2, zb + t).edges("|Z").fillet(1).cut(_at(zb - 1).pushPoints(c.oled_corners()).circle(1.5).extrude(4)),
        "oled_glass": bx(x - gw / 2, y - gh / 2, z - gt, x + gw / 2, y + gh / 2, z),
        "oled_header": bx(px, py, zb - 2.5, px + 10.16, py + 2.54, zb).union(_at(zb - 8.5).pushPoints(pins).rect(.64, .64).extrude(8.5 + t + .8)),
        "oled_plug": bx(px, py, zb - 2.5 - 14, px + 10.16, py + 2.54, zb - 2.5),
        "oled_back": bx(x - 13, y - 11, zb - 1.2, x + 13, y + 9, zb),    # parts on the back of the board
        "oled_screws": screws}


def oled_pixels():
    """Lit pixels of a sample screen as (x, y, size) squares, in case coordinates.

    Same layout as the firmware draws it (firmware/src/screen.h): pressure and temperature, change
    over 3 h with a trend arrow, curve of the last 6 h with a tick per hour."""
    import math
    from matplotlib import get_data_path
    from PIL import Image, ImageDraw, ImageFont
    f = lambda n, px: ImageFont.truetype(f"{get_data_path()}/fonts/ttf/{n}.ttf", px)
    im = Image.new("1", (128, 64))
    d = ImageDraw.Draw(im)
    d.fontmode = "1"
    d.text((0, 0), "1013.25", font=f("DejaVuSans-Bold", 21), fill=1, anchor="lt")
    d.text((127, 0), "hPa", font=f("DejaVuSans", 10), fill=1, anchor="rt")
    d.text((127, 12), "21.6°", font=f("DejaVuSans", 9), fill=1, anchor="rt")
    d.line([(0, 63), (127, 63)], fill=1)
    for t in range(1, 6):
        d.line([(127 - t * 128 // 6, 61), (127 - t * 128 // 6, 62)], fill=1)
    for seg in (((0, 22), (7, 29)), ((3, 29), (7, 29)), ((7, 29), (7, 25))):      # arrow: falling
        d.line(seg, fill=1)
    d.text((12, 29), "-1.9 hPa", font=f("DejaVuSans", 9), fill=1, anchor="ls")
    d.text((127, 29), "in 3 h", font=f("DejaVuSans", 9), fill=1, anchor="rs")
    hpa = [1013.25 + 2.6 / (1 + math.exp((k - 78) / 13)) - .35 * math.exp(-((k - 112) / 9) ** 2) + .12 * math.sin(k / 5) for k in range(128)]
    lo, hi = min(hpa), max(hpa)
    d.line([(k, 59 - round((v - lo) / (hi - lo) * 28)) for k, v in enumerate(hpa)], fill=1)
    x0, y0, p = c.OLED_XY[0] - 14.71, c.OLED_XY[1] + c.OLED_UP + 7.35, .23
    return [(x0 + p * i, y0 - p * (j + 1), .21) for j in range(64) for i in range(128) if im.getpixel((i, j))]


def hardware(plate=False):
    """Inserts, countersunk screws (M2 x 12, or M2 x 16 through the wall plate) and magnets."""
    hx, hy = c.HOLE
    cyl = lambda r, z0, z1: _at(z0).center(hx, hy).circle(r).extrude(z1 - z0)
    seat = (-c.PLATE_T + 1.4 if plate else c.HEAD_DEPTH - 1) + (c.HEAD_D - 3.8) / 2
    length = 16 if plate else 12
    screw = (cq.Workplane("XY", origin=(hx, hy, seat)).circle(1.9).workplane(offset=.9).circle(1.0).loft()
             .union(cyl(.98, seat + .5, seat + length))
             .cut(cq.Workplane("XY", origin=(hx, hy, seat - .01)).polygon(6, 1.5).extrude(.7)))
    four = lambda q: _join([c.at_corner(q, *k) for k in c.CORNERS])
    h = {"insert": four(cyl(c.INS_D / 2, c.INS_Z, c.INS_Z + c.INS_L).cut(cyl(1.0, 0, 40))), "screw": four(screw)}
    if plate:
        h["magnet"] = _join([_at(-c.PLATE_T + c.MAG_SKIN).center(*xy).circle(c.MAG_D / 2 - .15).extrude(c.MAG_H) for xy in c.MAG_XY])
    h["thread_mm"] = min(seat + length, c.INS_Z + c.INS_L) - c.INS_Z
    return h
