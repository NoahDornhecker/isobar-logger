"""Figures for the readmes, rendered from the current model with Blender Cycles.

    python tools/render.py                     all figures
    python tools/render.py 03_top 12_on_the_wall
    python tools/render.py --draft             small and noisy, for checking framing

Needs the `bpy` package (tools/requirements-render.txt), or a normal Blender install:
set the environment variable BLENDER to its executable.

Each entry of figures() is plain data: which parts, where, camera and labels. Labels are
anchored to 3D points of the model, so they follow when the geometry changes.
"""
import hashlib
import json
import math
import os
import pathlib
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
CACHE = HERE / ".cache"
SIZE = (1400, 1050)
SAMPLES = 14
LOOK = 2            # raise by one after changing materials, lights or label style: marks all figures outdated

DISPLAY = ["oled_pcb", "oled_glass", "oled_pixels"]
INSIDE = ["perf", "pads", "silk", "female", "male", "pins", "pico", "usb", "chip", "boot", "led", "sensor", "ring", "bmp", "smd"]


# ---------------------------------------------------------------- figure list
def figures():
    import isobar_case as c
    pi, top = math.pi, c.TOTAL
    flip = dict(rot=[pi, 0, 0])
    obj = lambda names, cut=None, **kw: [dict(mesh=n, cut=cut, **kw) for n in names]
    lx, ly = c.LED
    sx, sy = c.SENS_C
    hx, hy = c.HOLE
    up_z = lambda z: [0, c.PCB_W, top + z]               # placement for parts turned upside down
    turned = lambda x, y, z, dz=0: [x, c.PCB_W - y, top + dz - z]
    glow = dict(dot=[lx, ly, top + .03])
    f = {}
    f["01_closed"] = dict(objects=obj(["base", "lid", "plug"] + INSIDE), cam=dict(loc=[-70, -98, 122], at=[31, 25, 13], lens=66), **glow)
    f["02_open"] = dict(objects=obj(["base"] + INSIDE) + obj(["lid"], loc=[0, 0, 34]), cam=dict(loc=[-70, -150, 92], at=[35, 25, 28], lens=58))
    f["03_top"] = dict(objects=obj(["base", "lid"] + INSIDE), cam=dict(loc=[35, 25, 260], at=[35, 25, 0], lens=95, up=[0, 1, 0]), **glow,
                       labels=[["vent over the BMP581", [sx, sy, top], [.44, .055]], ["BOOTSEL", [*c.BOOTSEL, top], [.30, .955]],
                               ["status LED", [lx, ly, top], [.05, .955]]])
    f["04_sensor_corner"] = dict(objects=obj(["base", "lid"] + INSIDE), light="back", cam=dict(loc=[150, 140, 75], at=[35, 25, 12], lens=62),
                                 labels=[["pry slot", [c.PCB_L + c.OFF - .6, 25, c.SPLIT - .8], [.05, .93]]])
    f["05_underside"] = dict(objects=obj(["base", "lid", "screw12"], loc=up_z(0), **flip), cam=dict(loc=[-70, -105, 135], at=[35, 25, 14], lens=62),
                             labels=[["countersunk M2×12 (4×)", turned(hx, hy, c.HEAD_DEPTH - .7), [.03, .07]]])
    f["06_lid_inside"] = dict(objects=obj(["lid", "insert"], loc=up_z(0), **flip), cam=dict(loc=[-48, -82, 125], at=[34, 24, 10], lens=55),
                              labels=[["M2 insert (4×)", turned(hx, c.PCB_W - hy, c.INS_Z), [.40, .93]],
                                      ["LED shaft", turned(lx, ly, c.LED_END), [.04, .07]],
                                      ["baffle", turned(44, 27.2, c.z_top + 4.4), [.42, .07]]])
    f["07_board_layout"] = dict(objects=obj(["base"] + INSIDE), cam=dict(loc=[35, 25, 260], at=[35, 25, 0], ortho=100, up=[0, 1, 0]), overlay="layout")
    f["08_section_sensor"] = dict(objects=obj(["base", "lid"] + INSIDE, cut="sensor"), light="back", cam=dict(loc=[-75, -2, 52], at=[54, 25, 13.5], lens=72),
                                  labels=[["BMP581", [sx, sy, c.z_pico + .8], [.04, .07]], ["baffle", [sx, 27.2, 24], [.30, .07]],
                                          ["Pico", [sx, 14, c.z_pico], [.62, .07]], ["snap bead", [sx, -c.CLR - c.LIP_T - c.BEAD, c.SPLIT + 2.2], [.80, .93]],
                                          [f"{c.UNDER:.0f} mm for solder and wires", [sx, 19, c.z_pcb - 2.2], [.26, .93]]])
    f["09_section_screw"] = dict(objects=obj(["base", "lid", "wplate", "insert", "screw"] + INSIDE, cut="screw", loc=[0, 0, c.PLATE_T]),
                                 cam=dict(loc=[-4, -150, 46], at=[12.5, 2, 13.5], lens=125),
                                 labels=[["M2 heat-set insert", [hx + 1.3, hy, c.INS_Z + 2 + 4], [.40, .33]],
                                         ["nose holds the board down", [hx + 2.45, hy, c.z_top + .8 + 4], [.40, .40]],
                                         ["perfboard", [16, hy, c.z_pcb + .8 + 4], [.40, .47]],
                                         ["M2×16 countersunk", [hx, hy, 5.2], [.40, .685]],
                                         ["base", [23, hy, 1 + 4], [.70, .74]], ["wall plate", [23, hy, 2], [.70, .815]]])
    f["10_section_led"] = dict(objects=obj(["base", "lid"] + INSIDE, cut="led"), cam=dict(loc=[4, -150, 48], at=[13.5, 9, 19.5], lens=165),
                               labels=[[f"{c.LED_SKIN} mm skin, glows when the LED is on", [lx, ly, top - .1], [.47, .07]],
                                       [f"light shaft, {c.LED_BORE:.0f} mm bore", [lx + 2, ly, 24.6], [.54, .29]],
                                       ["onboard LED (GP25)", [lx, ly, c.z_pico + .4], [.47, .62]]])
    f["11_wall_plate"] = dict(objects=[o for names, dz in ((["base", "lid"], 0), (["magnet"], 13), (["wplate"], 27), (["screw"], 46))
                                       for o in obj(names, loc=up_z(dz), **flip)], cam=dict(loc=[-85, -150, 150], at=[35, 25, 38], lens=53),
                              labels=[["M2×16 (4×)", turned(hx, c.PCB_W - hy, 6, 46), [.05, .16]],
                                      ["keyholes, 30 mm apart", turned(c.KEY_X + 5, c.KEY_Y[0], -c.PLATE_T, 27), [.05, .07]],
                                      ["magnet 10×3 (4×)", turned(11, 41, -c.PLATE_T + c.MAG_SKIN, 13), [.03, .72]]])
    f["12_on_the_wall"] = dict(objects=obj(["base", "lid", "wplate", "plug"] + INSIDE, loc=[0, 0, c.PLATE_T]), cable=[-24, c.PICO_XY[1] + 10.5, c.z_usb + c.PLATE_T],
                               cam=dict(loc=[-56, -150, 134], at=[27, 24, 10], lens=50, up=[1, 0, 0]), dot=[lx, ly, top + c.PLATE_T + .03])
    # variant with the 1.3" OLED
    tall = top + c.OLED_RAISE
    ox, oy = c.OLED_XY
    zb = c.LID_IN + c.OLED_RAISE - c.OLED_GAP - c.OLED_GLASS[2] - c.OLED_PCB[2]         # back of the display board
    turned2 = lambda x, y, z: [x, c.PCB_W - y, tall - z]
    f["13_oled"] = dict(objects=obj(["base", "lid_oled", "plug"] + DISPLAY + INSIDE), dot=[lx, ly, tall + .03],
                        cam=dict(loc=[-45, -120, 138], at=[31, 25, 15], lens=66))
    f["14_oled_lid_inside"] = dict(objects=obj(["lid_oled", "insert", "oled_pcb", "oled_glass", "oled_header", "oled_back", "oled_screws"], loc=[0, c.PCB_W, tall], **flip),
                                   light="back", cam=dict(loc=[118, 135, 130], at=[34, 25, 12], lens=55),
                                   labels=[["4 pins for jumper wires", turned2(ox + 3.8, oy + 14.75, zb - 8), [.56, .07]],
                                           ["M2×4 (4×)", turned2(ox - 15.2, oy + 14.25, zb - 1.3), [.80, .16]],
                                           ["second baffle", turned2(ox + 18.9, 40, c.z_top + 4.4), [.05, .07]]])
    f["15_oled_layout"] = dict(objects=obj(["base"] + INSIDE), cam=dict(loc=[35, 25, 260], at=[35, 25, 0], ortho=100, up=[0, 1, 0]), overlay="layout_oled")
    f["16_oled_section"] = dict(objects=obj(["base", "lid_oled", "oled_pcb", "oled_glass", "oled_header", "oled_plug", "oled_back"] + INSIDE, cut="oled"), light="back",
                                cam=dict(loc=[-110, -4, 58], at=[ox, 25, 16], lens=70),
                                labels=[["display glass", [ox, oy + 6, zb + 2], [.30, .07]], ["window", [ox, oy + c.OLED_UP - 9.4, tall - 1.2], [.60, .07]],
                                        ["jumper plug", [ox, oy + 14.75, zb - 9], [.03, .93]], ["Pico", [ox, 14, c.z_pico], [.82, .93]]])
    for spec in f.values():                               # the lid is transparent: show what sits in it
        have = {o["mesh"] for o in spec["objects"]}
        for o in [o for o in spec["objects"] if o["mesh"] in ("lid", "lid_oled")]:
            inside = ["insert"] + (["oled_pcb", "oled_glass", "oled_header", "oled_plug", "oled_back", "oled_screws"] if o["mesh"] == "lid_oled" else [])
            spec["objects"] += [dict(o, mesh=n) for n in inside if n not in have and not (n == "oled_plug" and "rot" in o)]
    return f


# ---------------------------------------------------------------- meshes
def model_hash():
    h = hashlib.sha256()
    for p in (ROOT / "isobar_case.py", HERE / "electronics.py"):
        h.update(p.read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()[:16]


def export_meshes():
    """STL of every part (whole and cut open); cached until the model changes."""
    out = CACHE / model_hash()
    if (out / "done").exists():
        return out
    import electronics as el
    from electronics import c, cq
    print("exporting meshes ...", flush=True)
    p = el.parts()
    p.pop("wiring")
    p.update(base=c.make_base(), lid=c.make_lid(), wplate=c.make_plate())
    desk, wall = el.hardware(False), el.hardware(True)
    p.update(el.oled(), lid_oled=c.make_lid(oled=True))
    p.update(insert=wall["insert"], screw=wall["screw"], magnet=wall["magnet"], screw12=desk["screw"])
    keep = lambda x, y: cq.Workplane("XY").box(300, 300, 300, centered=False).translate((x, y, -100))
    cuts = {"": None, "sensor": keep(c.SENS_C[0], -100), "screw": keep(-100, c.HOLE[1]), "led": keep(-100, c.LED[1]), "oled": keep(c.OLED_XY[0], -100)}
    for tag, box in cuts.items():
        (out / tag).mkdir(parents=True, exist_ok=True)
        for n, s in p.items():
            if box is not None:
                if n in ("silk", "plug", "screw12") or (n.startswith("oled") and tag != "oled") or (n == "lid_oled" and tag != "oled"):
                    continue
                if not (tag == "screw" and n == "screw"):            # the screw itself stays whole
                    s = s.intersect(box)
                if not s.solids().size():
                    continue
            cq.exporters.export(s, str(out / tag / f"{n}.stl"), tolerance=.02, angularTolerance=.12)
    write_pixels(out / "oled_pixels.stl", el.oled_pixels(), c.LID_IN + c.OLED_RAISE - c.OLED_GAP + .02)
    (out / "done").write_text("")
    return out


def write_pixels(path, squares, z):
    """The lit pixels as a flat binary STL."""
    import numpy as np
    tri = np.zeros(2 * len(squares), dtype=np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")]))
    for k, (x, y, s) in enumerate(squares):
        a, b, c, d = (x, y, z), (x + s, y, z), (x + s, y + s, z), (x, y + s, z)
        tri["v"][2 * k], tri["v"][2 * k + 1] = (a, b, c), (a, c, d)
    path.write_bytes(b"\0" * 80 + np.uint32(len(tri)).tobytes() + tri.tobytes())


# ---------------------------------------------------------------- labels
INK = (22, 50, 58)
OLED_WIRES = (("GND", "GND", 38), ("3V3", "3V3 OUT", 36), ("SCL", "GP27", 32), ("SDA", "GP26", 31))       # signal, Pico name, Pico pin


def font(px):
    from matplotlib import get_data_path
    from PIL import ImageFont
    return ImageFont.truetype(os.path.join(get_data_path(), "fonts/ttf/DejaVuSans-Bold.ttf"), px)


def project(cam, size, p):
    import numpy as np
    loc, at, up = (np.array(cam.get(k, d), float) for k, d in (("loc", 0), ("at", 0), ("up", [0, 0, 1])))
    f = (at - loc) / np.linalg.norm(at - loc)
    r = np.cross(f, up); r /= np.linalg.norm(r)
    v = np.array(p, float) - loc
    k = size[0] / cam["ortho"] if "ortho" in cam else size[0] * cam["lens"] / 36 / (v @ f)
    return size[0] / 2 + k * (v @ r), size[1] / 2 - k * (v @ np.cross(r, f))


def draw_labels(im, spec):
    from PIL import ImageDraw
    d, W, H = ImageDraw.Draw(im), *im.size
    s = W / 1400
    fnt = font(round(26 * s))
    for text, anchor, (u, v) in spec.get("labels", []):
        x, y = project(spec["cam"], im.size, anchor)
        w, hh = d.textlength(text, font=fnt), 24 * s
        x0, y0 = u * W, v * H
        x1 = x0 + w + 28 * s
        inside = x0 <= x <= x1 and abs(y - y0) < hh * 1.2
        if not inside:
            ex = min(max(x, x0 + 14 * s), x1 - 14 * s)            # leader leaves the pill at the nearest point
            if ex != x:
                ex = x0 if x < x0 else x1
            for col, wd in (((255, 255, 255), 8), (INK, 4)):
                d.line([(x, y), (ex, y0)], fill=col, width=round(wd * s))
            q = 8 * s
            d.ellipse((x - q, y - q, x + q, y + q), fill=INK, outline="white", width=round(2 * s))
        d.rounded_rectangle((x0, y0 - hh, x1, y0 + hh), 9 * s, fill=INK, outline="white", width=round(2 * s))
        d.text((x0 + 14 * s, y0), text, font=fnt, fill="white", anchor="lm")


def draw_layout(im, spec, oled=False):
    """Soldering map: letters, hole numbers, the four sensor wires and, with `oled`, the display cable."""
    import isobar_case as c
    from PIL import Image, ImageDraw
    d, s = ImageDraw.Draw(im), im.width / 1400
    at = lambda x, y: project(spec["cam"], im.size, (x, y, 0))
    big, mid, small = font(round(24 * s)), font(round(22 * s)), font(round(21 * s))
    yb, xl = at(0, -c.OFF)[1], at(-c.OFF, 0)[0]
    n = lambda v: round(v * s)
    last = c.SENS_COL + 6
    for col in sorted({1, 5, 10, *((3, 9) if oled else ()), *range(c.SENS_COL, c.SENS_COL + 4), last, 24}):
        x = at(*c.hole(col, 1))[0]
        d.line([(x, yb + n(8)), (x, yb + n(22))], fill=INK, width=n(3))
        d.text((x, yb + n(28)), chr(64 + col), font=big, fill=INK, anchor="mt")
    for row in sorted({1, c.PICO_ROW, c.PICO_ROW + 7, c.SENS_ROW, 18}):
        y = at(*c.hole(1, row))[1]
        d.line([(xl - n(22), y), (xl - n(8), y)], fill=INK, width=n(3))
        d.text((xl - n(28), y), str(row), font=big, fill=INK, anchor="rm")
    d.text((im.width / 2, yb + n(66)), "letter printed on the board", font=mid, fill=INK, anchor="mt")
    d.text((xl, at(0, c.PCB_W + c.OFF)[1] - n(16)), 'hole number, counted from the "5X7CM" edge', font=mid, fill=INK, anchor="lb")

    # Pico row next to the sensor: pin 40 sits at the USB end, pin 21 at the far end
    pico = lambda pin: (c.PICO_COL + 40 - pin, c.PICO_ROW + 7)
    wires = (("3V3", "3V3 OUT", 36, 0, (255, 92, 92)), ("GND", "GND", 23, 1, (235, 235, 235)),
             ("SCL", "GP17", 22, 2, (255, 205, 60)), ("SDA", "GP16", 21, 3, (90, 190, 255)))

    def vertical(text, x, y, below, col, pill=False):
        w = int(d.textlength(text, font=small))
        t = Image.new("RGBA", (w + n(10), n(30)), (0, 0, 0, 0))
        if pill:
            ImageDraw.Draw(t).rounded_rectangle((0, n(1), w + n(9), n(29)), n(6), fill=INK)
        ImageDraw.Draw(t).text((n(5), n(15)), text, font=small, fill=col, anchor="lm")
        t = t.rotate(90, expand=True)
        im.paste(t, (int(x - t.width / 2), int(y if below else y - t.height)), t)

    for sens, name, pin, k, col in wires:
        a, b = at(*c.hole(*pico(pin))), at(*c.hole(c.SENS_COL + k, c.SENS_ROW))
        pts = [a, b]
        if abs(a[0] - b[0]) > 1:
            r0 = c.PICO_ROW + (9 if oled else 8)                  # leave hole 10 free for the display cable
            ym = (at(*c.hole(1, r0))[1] + at(*c.hole(1, r0 + 1))[1]) / 2
            pts = [a, (a[0], ym), (b[0], ym), b]
        d.line(pts, fill=col, width=n(7), joint="curve")
        for x, y in (a, b):
            d.ellipse((x - n(9), y - n(9), x + n(9), y + n(9)), fill=(20, 20, 20), outline=col, width=n(5))
        vertical(name, a[0], a[1] + n(14), True, col)
        vertical(sens, b[0], b[1] - n(14), False, col)
    if oled:
        for name, port, pin in OLED_WIRES:
            col = {w[0]: w[4] for w in wires}[name]
            a, b = at(*c.hole(*pico(pin))), at(*c.hole(41 - pin, c.PICO_ROW + 8))
            d.line([a, b], fill=col, width=n(9))
            for x, y in (a, b):
                d.ellipse((x - n(9), y - n(9), x + n(9), y + n(9)), fill=(20, 20, 20), outline=col, width=n(5))
            if port != "3V3 OUT":
                vertical(port, a[0], a[1] + n(14), True, col)
            vertical({"3V3": "VCC"}.get(name, name), b[0], at(*c.hole(1, 12))[1] - n(2), False, col, pill=True)
        xm, y = (at(*c.hole(3, 1))[0] + at(*c.hole(10, 1))[0]) / 2, at(*c.hole(1, 15))[1]
        w = d.textlength("wires to the display", font=mid) / 2 + n(12)
        d.rounded_rectangle((xm - w, y - n(20), xm + w, y + n(20)), n(8), fill=INK)
        d.text((xm, y), "wires to the display", font=mid, fill="white", anchor="mm")
    for k, name in ((4, "CSB"), (5, "SDO"), (6, "INT")):
        x, y = at(*c.hole(c.SENS_COL + k, c.SENS_ROW))
        vertical(name, x, y - n(14), False, (150, 150, 150))


# ---------------------------------------------------------------- driver
def render(names=None, draft=False):
    from PIL import Image
    sys.path[:0] = [str(ROOT), str(HERE)]
    figs = figures()
    unknown = set(names or []) - set(figs)
    if unknown:
        raise SystemExit(f"unknown figure(s): {', '.join(sorted(unknown))}\nknown: {', '.join(figs)}")
    meshes = export_meshes()
    out = CACHE / "draft" if draft else ROOT / "images"
    out.mkdir(parents=True, exist_ok=True)
    for name in names or figs:
        spec = figs[name]
        size = [SIZE[0] // 2, SIZE[1] // 2] if draft else list(SIZE)
        with tempfile.TemporaryDirectory() as tmp:
            job, png = pathlib.Path(tmp) / "job.json", pathlib.Path(tmp) / "out.png"
            job.write_text(json.dumps(dict(spec, meshes=str(meshes), size=size, samples=12 if draft else SAMPLES, out=str(png))))
            exe = os.environ.get("BLENDER")
            cmd = [exe, "-b", "--python", __file__, "--", "--job", str(job)] if exe else [sys.executable, __file__, "--job", str(job)]
            r = subprocess.run(cmd, capture_output=True, text=True)
            if not png.exists():
                raise SystemExit(f"{name}: Blender failed\n{r.stdout[-1500:]}\n{r.stderr[-1500:]}")
            im = Image.open(png).convert("RGB")
            draw_labels(im, spec)
            if "overlay" in spec:
                draw_layout(im, spec, oled=spec["overlay"] == "layout_oled")
            im.save(out / f"{name}.jpg", quality=90, subsampling=0, optimize=True)
        print(f"  {out.name}/{name}.jpg", flush=True)


# ---------------------------------------------------------------- runs inside Blender
def blender_job(path):
    import bpy
    import numpy as np
    from mathutils import Matrix, Vector
    job = json.load(open(path))
    bpy.ops.wm.read_factory_settings(use_empty=True)
    S = bpy.context.scene
    layer = 2 * math.pi / (0.2 * 20)                             # faint 0.2 mm layer lines

    def mat(col, rough=.5, metal=0., lines=False, emit=0., flakes=False, clear=False):
        m = bpy.data.materials.new("m"); m.use_nodes = True
        nt = m.node_tree; b = nt.nodes["Principled BSDF"]
        b.inputs["Base Color"].default_value = (*col, 1); b.inputs["Roughness"].default_value = rough; b.inputs["Metallic"].default_value = metal
        if emit:
            e = nt.nodes.new("ShaderNodeEmission"); e.inputs[0].default_value = (*col, 1); e.inputs[1].default_value = emit
            nt.links.new(e.outputs[0], nt.nodes["Material Output"].inputs["Surface"])
        if lines:
            tc, w, bp = (nt.nodes.new(t) for t in ("ShaderNodeTexCoord", "ShaderNodeTexWave", "ShaderNodeBump"))
            w.bands_direction = "Z"; w.inputs["Scale"].default_value = layer
            bp.inputs["Strength"].default_value = .18; bp.inputs["Distance"].default_value = .05
            nt.links.new(tc.outputs["Object"], w.inputs["Vector"]); nt.links.new(w.outputs["Fac"], bp.inputs["Height"]); nt.links.new(bp.outputs["Normal"], b.inputs["Normal"])
        if clear:
            b.inputs["Transmission Weight"].default_value = .80; b.inputs["IOR"].default_value = 1.35; b.inputs["Subsurface Weight"].default_value = .5; b.inputs["Subsurface Scale"].default_value = 5.0
            lp, tr, ms, mu = (nt.nodes.new(t) for t in ("ShaderNodeLightPath", "ShaderNodeBsdfTransparent", "ShaderNodeMixShader", "ShaderNodeMath"))   # let light into the case
            tr.inputs[0].default_value = (.70, .95, .45, 1); mu.operation = "MULTIPLY"; mu.inputs[1].default_value = .75
            nt.links.new(lp.outputs["Is Shadow Ray"], mu.inputs[0]); nt.links.new(mu.outputs[0], ms.inputs[0]); nt.links.new(b.outputs[0], ms.inputs[1]); nt.links.new(tr.outputs[0], ms.inputs[2])
            nt.links.new(ms.outputs[0], nt.nodes["Material Output"].inputs["Surface"])
        if flakes:                                               # glitter: 0.15 mm cells, a few of them mirror-like
            tc, vo, sep, gt, mx, ad, nm = (nt.nodes.new(t) for t in ("ShaderNodeTexCoord", "ShaderNodeTexVoronoi", "ShaderNodeSeparateColor", "ShaderNodeMath", "ShaderNodeMix", "ShaderNodeVectorMath", "ShaderNodeVectorMath"))
            vo.inputs["Scale"].default_value = 7.0; nt.links.new(tc.outputs["Object"], vo.inputs["Vector"]); nt.links.new(vo.outputs["Color"], sep.inputs[0])
            gt.operation = "GREATER_THAN"; gt.inputs[1].default_value = .965; nt.links.new(sep.outputs[0], gt.inputs[0])
            mx.data_type = "RGBA"; mx.inputs[6].default_value = (*col, 1); mx.inputs[7].default_value = (.75, .76, .80, 1)
            nt.links.new(gt.outputs[0], mx.inputs[0]); nt.links.new(mx.outputs[2], b.inputs["Base Color"]); nt.links.new(gt.outputs[0], b.inputs["Metallic"])
            sc = nt.nodes.new("ShaderNodeVectorMath"); sc.operation = "SCALE"; sb = nt.nodes.new("ShaderNodeVectorMath"); sb.operation = "SUBTRACT"; sb.inputs[1].default_value = (.5, .5, .5)
            nt.links.new(vo.outputs["Color"], sb.inputs[0]); nt.links.new(sb.outputs[0], sc.inputs[0]); nt.links.new(gt.outputs[0], sc.inputs["Scale"])
            ad.operation = "ADD"; nm.operation = "NORMALIZE"; nt.links.new(bp.outputs["Normal"], ad.inputs[0]); nt.links.new(sc.outputs[0], ad.inputs[1])
            nt.links.new(ad.outputs[0], nm.inputs[0]); nt.links.new(nm.outputs[0], b.inputs["Normal"])
        return m

    black, petrol, steel = ((.012, .012, .013), .45), ((.015, .115, .14), .5, 0, True), ((.62, .62, .64), .28, 1)
    look = dict(lid=((.80, .785, .74), .55, 0, True), base=petrol, wplate=petrol, perf=((.045, .25, .095), .4), pads=((.72, .72, .70), .35, 1),
                silk=((.42, .62, .46), .6), pico=((.01, .13, .045), .35), female=black, male=black, pins=((.85, .62, .25), .25, 1), usb=((.7, .7, .72), .28, 1),
                chip=((.01, .01, .012), .4), boot=((.85, .85, .82), .4), led=((.45, 1, .12), .5, 0, False, 6), sensor=((.028, .028, .03), .45),
                ring=((.85, .72, .32), .3, 1), bmp=((.75, .75, .76), .3, 1), smd=((.10, .10, .105), .45), plug=((.018, .018, .02), .5),
                lid_oled=((.80, .785, .74), .55, 0, True), oled_pcb=((.012, .035, .16), .4), oled_glass=((.004, .004, .005), .06), oled_header=((.02, .02, .02), .45),
                oled_plug=((.02, .02, .02), .45), oled_back=((.02, .02, .024), .45), oled_screws=steel, oled_pixels=((.80, .92, 1), .5, 0, False, 5),
                insert=((.80, .55, .20), .3, 1), screw=steel, screw12=steel, magnet=((.78, .78, .80), .18, 1))

    def add(o):
        f = pathlib.Path(job["meshes"]) / (o.get("cut") or "") / f"{o['mesh']}.stl"
        if not f.exists():                                       # nothing left of it behind the cut
            return
        raw = np.frombuffer(f.read_bytes()[84:], dtype=np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")]))
        v, idx = np.unique(np.round(raw["v"].reshape(-1, 3), 5), axis=0, return_inverse=True)
        me = bpy.data.meshes.new(o["mesh"]); me.from_pydata(v.tolist(), [], idx.reshape(-1, 3).tolist()); me.validate(); me.update()
        me.polygons.foreach_set("use_smooth", [True] * len(me.polygons)); me.set_sharp_from_angle(angle=math.radians(25))
        me.materials.append(mats.setdefault(o["mesh"], mat(*look[o["mesh"]])))
        ob = bpy.data.objects.new(o["mesh"], me); ob.location = o.get("loc", (0, 0, 0)); ob.rotation_euler = o.get("rot", (0, 0, 0))
        S.collection.objects.link(ob)

    # Prusament PETG: Neon Green Transparent lid, Galaxy Black base and wall plate
    galaxy, neon = ((.020, .019, .021), .36, 0, True, 0., True), ((.50, .90, .16), .20, 0, True, 0., False, True)
    look.update(base=galaxy, wplate=galaxy, lid=neon, lid_oled=neon)
    mats = {}
    for o in job["objects"]:
        add(o)
    if "cable" in job:
        x, y, z = job["cable"]
        bpy.ops.mesh.primitive_cylinder_add(radius=1.9, depth=260, location=(x - 128, y, z), rotation=(0, math.pi / 2, 0), vertices=48)
        bpy.context.object.data.materials.append(mat(*look["plug"]))
    if "dot" in job:                                             # illustrated glow of the LED window
        x, y, z = job["dot"]
        bpy.ops.mesh.primitive_circle_add(radius=1.5, fill_type="NGON", location=(x, y, z), vertices=64)
        bpy.context.object.data.materials.append(mat((.12, .85, .03), emit=2.6))
        li = bpy.data.lights.new("g", "POINT"); li.energy = 900; li.color = (.45, 1, .15); li.shadow_soft_size = 1.2
        l2 = bpy.data.lights.new("g2", "POINT"); l2.energy = 2500; l2.color = (.35, 1, .10); l2.shadow_soft_size = .8; g2 = bpy.data.objects.new("g2", l2); g2.location = (x, y, z - 6.5); S.collection.objects.link(g2)
        g = bpy.data.objects.new("g", li); g.location = (x, y, z + 1.6); g.visible_camera = False; S.collection.objects.link(g)
    fl = bpy.data.meshes.new("floor"); q = 6000
    fl.from_pydata([(-q, -q, 0), (q, -q, 0), (q, q, 0), (-q, q, 0)], [], [(0, 1, 2, 3)]); fl.materials.append(mat((.62, .63, .63), .7))
    S.collection.objects.link(bpy.data.objects.new("floor", fl))

    def area(loc, size, energy):
        li = bpy.data.lights.new("a", "AREA"); li.size = size; li.energy = energy
        ob = bpy.data.objects.new("a", li); ob.location = loc
        ob.rotation_euler = (Vector((35, 25, 10)) - Vector(loc)).to_track_quat("-Z", "Y").to_euler()
        ob.visible_camera = False; S.collection.objects.link(ob)

    if job.get("light") == "back":
        area((-20, 260, 190), 60, 2.0e6); area((330, 40, 170), 120, 1.0e6)
    else:
        area((-170, 140, 120), 60, 1.7e6); area((200, -120, 160), 160, 3.5e5); area((-60, -220, 60), 140, 1.6e5)
    w = bpy.data.worlds.new("w"); S.world = w; w.use_nodes = True
    bg = w.node_tree.nodes["Background"]; bg.inputs[0].default_value = (.75, .82, .9, 1); bg.inputs[1].default_value = .35

    k = job["cam"]
    cam = bpy.data.cameras.new("c"); cam.clip_end = 20000
    if "ortho" in k:
        cam.type = "ORTHO"; cam.ortho_scale = k["ortho"]
    else:
        cam.lens = k["lens"]
    co = bpy.data.objects.new("c", cam); co.location = k["loc"]; S.collection.objects.link(co); S.camera = co
    f = (Vector(k["at"]) - Vector(k["loc"])).normalized(); r = f.cross(Vector(k.get("up", (0, 0, 1)))).normalized()
    co.rotation_euler = Matrix((r, r.cross(f), -f)).transposed().to_euler()

    S.render.engine = "CYCLES"; S.cycles.device = "CPU"; S.cycles.samples = job["samples"]; S.cycles.use_denoising = True; S.cycles.max_bounces = 9; S.cycles.transmission_bounces = 9; S.cycles.transparent_max_bounces = 12
    S.cycles.use_adaptive_sampling = True; S.cycles.adaptive_threshold = .03
    S.render.resolution_x, S.render.resolution_y = job["size"]
    S.view_settings.view_transform = "AgX"; S.view_settings.look = "AgX - Medium High Contrast"; S.view_settings.exposure = -.45
    S.render.image_settings.file_format = "PNG"; S.render.filepath = job["out"]
    bpy.ops.render.render(write_still=True)


if __name__ == "__main__":
    if "--job" in sys.argv:
        blender_job(sys.argv[sys.argv.index("--job") + 1])
    else:
        args = [a for a in sys.argv[1:] if not a.startswith("-")]
        render(args, draft="--draft" in sys.argv)
