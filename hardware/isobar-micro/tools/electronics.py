"""Nominal mock-up of the two boards, the wires and a USB plug, for the fit check and the figures."""
import pathlib
import sys

import cadquery as cq

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import isobar_micro as c  # noqa: E402
from isobar_micro import bx, cyl  # noqa: E402

PIN_X = [2.86 + 2.54 * i for i in range(7)]                       # XIAO pads from the USB end
XIAO_PINS = {"5V": (0, 1), "GND": (1, 1), "3V3": (2, 1), "D10": (3, 1), "D9": (4, 1), "D8": (5, 1), "D7": (6, 1),
             "D0": (0, -1), "D1": (1, -1), "D2": (2, -1), "D3": (3, -1), "D4": (4, -1), "D5": (5, -1), "D6": (6, -1)}
WIRE_D = .8
SENS_PINS = ["3V3", "GND", "SCL", "SDA", "CSB", "SDO", "INT"]     # from y = +7.62 downwards
WIRES = (("3V3", "3V3", "3V3"), ("GND", "GND", "GND"), ("SCL", "D5", "SCL"), ("SDA", "D4", "SDA"))   # signal, XIAO, sensor


def xiao_pin(name):
    i, side = XIAO_PINS[name]
    return PIN_X[i], 7.62 * side


def sens_pin(name):
    return c.X_SENS + c.SENS_HDR, 7.62 - 2.54 * SENS_PINS.index(name)


def _at(z):
    return cq.Workplane("XY", origin=(0, 0, z))


def _join(shapes):
    out = shapes[0]
    for s in shapes[1:]:
        out = out.union(s)
    return out


def _wire(a, b, z, lanes):
    """Insulated wire (30 AWG, d = 0.8 mm) under the boards."""
    top = c.z_pcb + .3
    pts = [(*a, top), (*a, z), *[(*q, z) for q in lanes], (*b, z), (*b, top)]
    v = [cq.Vector(*q) for q in pts]
    out = None
    for p0, p1 in zip(v, v[1:]):
        d = p1 - p0
        seg = cq.Workplane(cq.Plane(origin=p0.toTuple(), normal=d.toTuple())).circle(WIRE_D / 2).extrude(d.Length)
        ball = cq.Workplane("XY").sphere(WIRE_D / 2).translate(p1.toTuple())
        out = seg.union(ball) if out is None else out.union(seg).union(ball)
    return out


def parts():
    p, zx, zs = {}, c.z_xiao, c.z_sens
    pads = [xiao_pin(n) for n in XIAO_PINS]
    pcb = bx(0, -c.XIAO_W / 2, c.z_pcb, c.XIAO_L, c.XIAO_W / 2, zx).edges("|Z").fillet(1.9)
    p["xiao"] = pcb.cut(_at(c.z_pcb - 1).pushPoints(pads).circle(.45).extrude(4))
    p["xiao_pads"] = _at(zx).pushPoints([(x, y + (.35 if y > 0 else -.35)) for x, y in pads]).slot2D(2.4, 1.55, 90).extrude(.04).cut(_at(zx - 1).pushPoints(pads).circle(.45).extrude(3))
    w, h = c.USB_SHELL
    p["usb"] = bx(-c.USB_OUT, -w / 2, c.z_usb - h / 2, 6.0, w / 2, c.z_usb + h / 2).edges("|X").fillet(1.3)
    sx, sy, sl, sw, sh = c.SHIELD
    p["shield"] = bx(sx - sl / 2, sy - sw / 2, zx, sx + sl / 2, sy + sw / 2, zx + sh).edges("|Z").fillet(.5)
    p["buttons"] = _join([bx(x - .8, y - 1.2, zx, x + .8, y + 1.2, zx + .4).union(cyl(x, y, 1.1, zx + .4, zx + .5)) for x, y in c.BUTTONS])
    p["led_user"] = bx(c.LEDS[0][0] - .8, c.LEDS[0][1] - .4, zx, c.LEDS[0][0] + .8, c.LEDS[0][1] + .4, zx + .5)
    p["led_charge"] = bx(c.LEDS[1][0] - .8, c.LEDS[1][1] - .4, zx, c.LEDS[1][0] + .8, c.LEDS[1][1] + .4, zx + .5)
    p["antenna"] = bx(18.8, .5, zx, 20.8, 5.7, zx + 1.1)
    p["ufl"] = bx(18.1, -5.8, zx, 20.9, -2.8, zx + 1.25)

    x0 = c.X_SENS
    holes = [(x0 + c.SENS_HOLE[0], y) for y in (-c.SENS_HOLE[1], c.SENS_HOLE[1])]
    hdr = [sens_pin(n) for n in SENS_PINS]
    p["sensor"] = (bx(x0, -c.SENS_W / 2, c.z_pcb, x0 + c.SENS_L, c.SENS_W / 2, zs).edges("|Z").fillet(1.4)
                   .cut(_at(c.z_pcb - 1).pushPoints(holes).circle(1.0).extrude(4)).cut(_at(c.z_pcb - 1).pushPoints(hdr).circle(.45).extrude(4)))
    p["sensor_pads"] = _at(zs).pushPoints(hdr).circle(.95).circle(.45).extrude(.04).union(_at(zs).pushPoints(holes).circle(2).circle(1).extrude(.04))
    p["bmp"] = bx(c.CHIP[0] - 1, -1, zs, c.CHIP[0] + 1, 1, zs + .8)
    p["smd"] = _join([bx(x0 + a, y - n / 2, zs, x0 + a + m, y + n / 2, zs + q) for a, y, m, n, q in ((7.05, 5, 1.05, 2.7, .8), (7.8, -3.8, .6, 1, .4), (10.3, -3.8, .6, 1, .4), (12.7, 2.1, 1, .5, .4))])

    p["plug"] = bx(-24, -6.2, c.z_usb - 3.4, c.OX0 - .15, 6.2, c.z_usb + 3.4).edges("|X").fillet(1.8)
    lo, hi = c.FLOOR + .6, c.FLOOR + 1.5                         # SDA and SCL cross, one above the other
    xd = c.X_DIV + c.DIVIDER / 2
    lanes = {"3V3": (lo, [(9.2, 5.9), (xd, 5.9)]), "GND": (lo, [(6.8, 4.6), (xd, 4.6)]),
             "SDA": (lo, [(14.6, -5.6), (xd, -.6)]), "SCL": (hi, [(16.4, -5.6), (xd, 1.7)])}
    for n, a, b in WIRES:
        p[f"wire_{n}"] = _wire(xiao_pin(a), sens_pin(b), *lanes[n])
    # solder joints under the boards: 1.4 mm high cones
    p["joints"] = _join([cyl(x, y, 1.7, c.z_pcb - 1.4, c.z_pcb) for x, y in pads + hdr])
    return p


def magnets():
    z = c.FLOOR - c.MAG_FLOOR + c.MAG_SKIN
    return _join([cyl(x, 0, c.MAG_D - .3, z, z + c.MAG_H) for x in c.MAG_X])
