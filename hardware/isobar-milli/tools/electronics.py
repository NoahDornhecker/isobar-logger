"""Nominal mock-up of the boards, the wires and a USB plug, for the fit check and the figures.

Part positions of the Pico and Pico W: Raspberry Pi's mechanical drawing and the Ki-Lime Pi Pico library
(github.com/recursivenomad/ki-lime-pi-pico).
"""
import pathlib
import sys

import cadquery as cq

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import isobar_milli as c  # noqa: E402
from isobar_milli import bx, cyl  # noqa: E402

WIRE_D = 1.7                                                     # 22 AWG with thick insulation
SENS_PINS = ["3V3", "GND", "SCL", "SDA", "CSB", "SDO", "INT"]     # from y = +7.62 downwards
WIRES = (("3V3", 36, "3V3"), ("GND", 23, "GND"), ("SCL", 22, "SCL"), ("SDA", 21, "SDA"))      # signal, Pico pin, sensor; the same pins as in isobar-case
SMD = {"common": ((6.6, 6.0, 2.7, 1.65, .95), (10.9, 6.0, 2.5, 2.0, 1.2)),                    # centre x, y, size x, y, height
       "pico":   ((26.0, 0, 7, 7, .9), (10.9, 2.9, 2.5, 2.5, .75), (19.1, -3.8, 2, 3, .6), (8.4, 2.9, 1.25, 2, 1.25), (13.4, 2.9, 1.25, 2, 1.25), (18.3, 6.4, .8, 1.6, .8), (34.55, -2.3, 2.5, 3.2, .6)),
       "pico_w": ((23.95, 0, 7, 7, .9), (10.9, 2.3, 4, 3, .75), (7.43, 1.9, 1.25, 2, 1.25), (14.71, 2.01, 1.25, 2, 1.25), (16.43, 2.01, 1.25, 2, 1.25), (16.81, -3.32, 2, 3, .6), (17.74, 6.49, .8, 1.6, .8), (30.41, -4.7, 2.5, 3.2, .6))}
SHIELD = (37.8, 0, 10, 12, 1.7)                                  # WiFi module, Pico W only


def sens_pin(name):
    return c.X_SENS + c.SENS_HDR, 7.62 - 2.54 * SENS_PINS.index(name)


def _at(z):
    return cq.Workplane("XY", origin=(0, 0, z))


def _join(shapes):
    out = shapes[0]
    for s in shapes[1:]:
        out = out.union(s)
    return out


def _block(x, y, sx, sy, h, z):
    return bx(x - sx / 2, y - sy / 2, z, x + sx / 2, y + sy / 2, z + h)


def _wire(a, b, path):
    """Insulated wire from pad a to pad b through the given points."""
    top = c.z_pcb + .3
    v = [cq.Vector(*q) for q in [(*a, top), (*a, path[0][2]), *path, (*b, path[-1][2]), (*b, top)]]
    out = None
    for p0, p1 in zip(v, v[1:]):
        d = p1 - p0
        seg = cq.Workplane(cq.Plane(origin=p0.toTuple(), normal=d.toTuple())).circle(WIRE_D / 2).extrude(d.Length)
        seg = seg.union(cq.Workplane("XY").sphere(WIRE_D / 2).translate(p1.toTuple()))
        out = seg if out is None else out.union(seg)
    return out


def joint(x, y):
    """Solder joint under a board."""
    return cyl(x, y, 1.7, c.z_pcb - 1.4, c.z_pcb)


def parts(board="pico_w"):
    p, zt, zs = {}, c.z_pico, c.z_sens
    pads = [c.PIN(n) for n in range(1, 41)]
    holes = [(x, y) for x in (2.0, 49.0) for y in (-5.7, 5.7)]
    p["pico"] = (bx(0, -c.PICO_W / 2, c.z_pcb, c.PICO_L, c.PICO_W / 2, zt).edges("|Z").fillet(.4)
                 .cut(_at(c.z_pcb - 1).pushPoints(holes).circle(1.05).extrude(4)).cut(_at(c.z_pcb - 1).pushPoints(pads).circle(.5).extrude(4)))
    p["pico_pads"] = (_at(zt).pushPoints([(x, y + (.35 if y > 0 else -.35)) for x, y in pads]).slot2D(2.4, 1.6, 90).extrude(.04).cut(_at(zt - 1).pushPoints(pads).circle(.5).extrude(3))
                      .union(_at(zt).pushPoints(holes).circle(1.8).circle(1.05).extrude(.04)))
    w, h = c.USB_SHELL
    mouth = bx(-c.USB_OUT, -w / 2 - .35, zt - .3, -c.USB_OUT + .5, w / 2 + .35, zt + h + .3)
    p["usb"] = bx(-c.USB_OUT, -w / 2, zt + .01, 4.6, w / 2, zt + h).union(mouth)
    p["bootsel"] = _block(*c.BOOTSEL, 4.25, 3.2, 1.6, zt).union(cyl(*c.BOOTSEL, 2.0, zt + 1.6, zt + 2.0))
    p["led"] = _block(*c.LED, .8, 1.6, .6, zt)
    p["pico_smd"] = _join([_block(*q, zt) for q in SMD["common"] + SMD[board]])
    if board == "pico_w":
        p["shield"] = _block(*SHIELD, zt).edges("|Z").fillet(.6)

    x0 = c.X_SENS
    holes = [(x0 + c.SENS_HOLE[0], y) for y in (-c.SENS_HOLE[1], c.SENS_HOLE[1])]
    hdr = [sens_pin(n) for n in SENS_PINS]
    p["sensor"] = (bx(x0, -c.SENS_W / 2, c.z_pcb, x0 + c.SENS_L, c.SENS_W / 2, zs).edges("|Z").fillet(1.4)
                   .cut(_at(c.z_pcb - 1).pushPoints(holes).circle(1.0).extrude(4)).cut(_at(c.z_pcb - 1).pushPoints(hdr).circle(.45).extrude(4)))
    p["sensor_pads"] = _at(zs).pushPoints(hdr).circle(.95).circle(.45).extrude(.04).union(_at(zs).pushPoints(holes).circle(2).circle(1).extrude(.04))
    p["bmp"] = bx(c.CHIP[0] - 1, -1, zs, c.CHIP[0] + 1, 1, zs + .8)
    p["smd"] = _join([bx(x0 + a, y - n / 2, zs, x0 + a + m, y + n / 2, zs + q) for a, y, m, n, q in ((7.05, 5, 1.05, 2.7, .8), (7.8, -3.8, .6, 1, .4), (10.3, -3.8, .6, 1, .4), (12.7, 2.1, 1, .5, .4))])

    p["plug"] = bx(-26, -5.3, c.z_usb - 3.6, c.OX0 - .15, 5.3, c.z_usb + 3.6).edges("|X").fillet(1.8)
    lo = c.FLOOR + .1 + WIRE_D / 2                               # two layers under the boards, a third in the free space between the dividers
    hi, over = lo + WIRE_D + .1, lo + 2 * WIRE_D + .2
    m0, m1 = c.X_DIV + c.DIVIDER, c.X_DIV2
    path = {"3V3": [(m0 + .5, 8.89, lo)],
            "GND": [(45.3, 7.1, hi), (46.4, 7.1, lo), (m0 + .5, 7.1, lo), (m1, 5.08, lo)],
            "SCL": [(48.3, 7.1, hi), (m0 + .5, 7.1, hi), (m1 + .1, 2.54, hi)],
            "SDA": [(m0 + .95, 8.89, hi), (m0 + .95, 8.7, over), (m1 - .95, .2, over), (m1 - .95, 0, hi)]}
    for n, a, b in WIRES:
        p[f"wire_{n}"] = _wire(c.PIN(a), sens_pin(b), path[n])
    used = [c.PIN(a) for _, a, _ in WIRES] + [sens_pin(b) for *_, b in WIRES]
    p["joints"] = _join([joint(*q) for q in used])
    return p


def magnets():
    return _join([cyl(x, 0, c.MAG_D - .3, c.MAG_SKIN, c.MAG_SKIN + c.MAG_H) for x in c.MAG_X])
