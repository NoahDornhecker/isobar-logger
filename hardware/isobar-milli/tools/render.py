"""Figures for the readme, rendered from the current model with Blender Cycles.

    python tools/render.py                 all figures
    python tools/render.py 01_closed       one figure
    python tools/render.py --draft         small and noisy, for checking framing

Needs the `bpy` package (tools/requirements-render.txt), or a normal Blender install:
set the environment variable BLENDER to its executable.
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
OTHERS = {"case": "isobar_case", "micro": "isobar_micro"}       # the other two cases, only for the size comparison

PICO = ["pico", "pico_pads", "usb", "shield", "bootsel", "led", "pico_smd"]
SENSOR = ["sensor", "sensor_pads", "bmp", "smd"]
WIRES = ["wire_3V3", "wire_GND", "wire_SCL", "wire_SDA", "joints"]
INSIDE = PICO + SENSOR + WIRES


# ---------------------------------------------------------------- figure list
def others():
    return all((ROOT.parent / f"isobar-{k}" / f"{m}.py").exists() for k, m in OTHERS.items())


def figures():
    import isobar_milli as c
    pi, top, mid = math.pi, c.TOTAL, (c.OX0 + c.OX1) / 2
    obj = lambda names, cut=None, **kw: [dict(mesh=n, cut=cut, **kw) for n in names]
    dot = dict(dot=[*c.LED, top + .03])
    f = {}
    f["01_closed"] = dict(objects=obj(["base", "lid", "plug"] + INSIDE), cam=dict(loc=[-66, -118, 112], at=[33, 0, 3], lens=62), **dot)
    f["02_open"] = dict(objects=obj(["base"] + INSIDE) + obj(["lid"], loc=[0, 0, 27]), cam=dict(loc=[-52, -158, 92], at=[36.5, 0, 16], lens=62))
    f["03_vents"] = dict(objects=obj(["base", "lid"] + INSIDE), light="back", cam=dict(loc=[176, 92, 84], at=[40, 1, 3], lens=70))
    f["04_wiring"] = dict(objects=obj(["base"] + PICO + SENSOR), cam=dict(loc=[mid, 0, 200], at=[mid, 0, 0], ortho=90, up=[0, 1, 0]), overlay="wiring")
    f["05_section"] = dict(objects=obj(["base", "lid"] + INSIDE, cut="mid"), cam=dict(loc=[24, -190, 60], at=[mid, 0, 5.0], lens=78),
                           labels=[["Pico or Pico W", [24, 0, c.z_pico + .6], [.16, .20]], ["two walls with air between", [c.X_DIV + c.DIVIDER + c.MOAT / 2, 0, 7], [.30, .10]],
                                   ["BMP581", [c.CHIP[0], 0, c.z_sens + .5], [.80, .20]], ["4 mm for solder joints and 22 AWG wires", [32, 0, c.FLOOR + 2], [.28, .85]]])
    f["06_inside"] = dict(objects=obj(["base"]) + obj(["lid"], loc=[0, 34, top], rot=[pi, 0, 0]), cam=dict(loc=[-24, -108, 128], at=[36, 14, 1], lens=54),
                          labels=[["spring tongue with snap bead (6x)", [c.BEAD_X[0], -c.YI - .5, c.SPLIT + c.LIP_H], [.04, .92]], ["pegs for the sensor board", [c.X_SENS + c.SENS_HOLE[0], -7, c.z_sens + .4], [.64, .92]],
                                  ["two walls", [c.X_DIV + .6, 34, top - c.z_pcb - .35], [.40, .06]], ["the wires pass here", [c.X_DIV + .6, 7.9, c.FLOOR + .2], [.70, .55]]])
    f["07_magnets"] = dict(objects=obj(["base"]) + obj(["magnets"], loc=[0, 0, 15]), cam=dict(loc=[-52, -128, 112], at=[36, 0, 7], lens=62),
                           labels=[["magnet 10 x 3 mm (2x, optional)", [c.MAG_X[0], 0, 15 + c.MAG_SKIN + c.MAG_H], [.06, .10]]])
    f["09_wires"] = dict(objects=obj(["base"] + WIRES), cam=dict(loc=[34, -28, 54], at=[52.2, 4.4, 2.5], lens=62),
                         labels=[["3V3 on the floor, under the pins", [42.0, 8.3, c.FLOOR + 1.8], [.02, .92]], ["GND on the floor", [48.0, 6.5, c.FLOOR + 1.6], [.18, .80]], ["SCL on top of GND", [50.4, 6.9, c.FLOOR + 3.6], [.05, .14]],
                                 ["SDA up and over the others", [c.X_DIV + c.DIVIDER + 2, 4.6, c.FLOOR + 5.4], [.56, .12]], ["to the sensor", [c.X_SENS + c.SENS_HDR, 2.54, c.z_pcb], [.78, .62]]])
    if others():
        f["08_sizes"] = dict(objects=obj(["case_base", "case_lid"], loc=[-6, 20, 0]) + obj(["base", "lid", *INSIDE], loc=[-4, -8, 0]) + obj(["micro_base", "micro_lid"], loc=[-4, -44, 0]),
                             cam=dict(loc=[-110, -210, 215], at=[29, 14, 2], lens=58), dot=[c.LED[0] - 4, c.LED[1] - 8, top + .03],
                             labels=[["Isobar", [66, 60, 29], [.80, .12]], ["Isobar milli", [70, -8, top], [.80, .50]], ["Isobar micro", [36, -44, 10.6], [.76, .86]]])
    return f


# ---------------------------------------------------------------- meshes
def export_meshes():
    """STL of every part (whole and cut open); cached until the model changes."""
    h = hashlib.sha256()
    for p in (ROOT / "isobar_milli.py", HERE / "electronics.py"):
        h.update(p.read_bytes().replace(b"\r\n", b"\n"))
    out = CACHE / h.hexdigest()[:16]
    if (out / "done").exists():
        return out
    import electronics as el
    from electronics import c, cq
    print("exporting meshes ...", flush=True)
    p = el.parts()
    p.update(base=c.make_base(), lid=c.make_lid(), magnets=el.magnets())
    keep = {"mid": cq.Workplane("XY").box(300, 300, 300, centered=(True, False, True))}
    for tag in ("", "mid"):
        (out / tag).mkdir(parents=True, exist_ok=True)
        for n, s in p.items():
            if tag:
                s = s.intersect(keep[tag])
                if not s.solids().size():
                    continue
            cq.exporters.export(s, str(out / tag / f"{n}.stl"), tolerance=.012, angularTolerance=.12)
    if others():
        import importlib
        for k, m in OTHERS.items():
            sys.path.append(str(ROOT.parent / f"isobar-{k}"))
            other = importlib.import_module(m)
            for n, q in ((f"{k}_base", other.make_base()), (f"{k}_lid", other.make_lid())):
                cq.exporters.export(q, str(out / f"{n}.stl"), tolerance=.02, angularTolerance=.12)
    (out / "done").write_text("")
    return out


# ---------------------------------------------------------------- labels
INK = (22, 50, 58)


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


def draw_wiring(im, spec):
    """The four wires and the pin names, drawn over the top view."""
    import electronics as el
    from PIL import ImageDraw
    c = el.c
    d, s = ImageDraw.Draw(im), im.width / 1400
    at = lambda q: project(spec["cam"], im.size, (*q, 0))
    n = lambda v: round(v * s)
    big = font(n(27))
    names = {36: "pin 36: 3V3", 23: "pin 23: GND", 22: "pin 22: GP17 (SCL)", 21: "pin 21: GP16 (SDA)"}
    col = {"3V3": (255, 84, 84), "GND": (238, 238, 238), "SCL": (255, 205, 60), "SDA": (90, 190, 255)}
    y_top, y_bot = at((0, 13.6))[1], at((0, -13.6))[1]
    way = {"3V3": [(12.8, 7.3), (57, 7.3)], "GND": [(45.9, 5.6), (57, 5.08)], "SCL": [(48.4, 6.45), (53.4, 6.45), (56.6, 2.54)], "SDA": [(53.4, 8.89), (56.0, 0)]}
    for sig, a, b in reversed(el.WIRES):
        pts = [at(q) for q in (c.PIN(a), *way[sig], el.sens_pin(b))]
        d.line(pts, fill=(15, 15, 15), width=n(11), joint="curve")
        d.line(pts, fill=col[sig], width=n(6), joint="curve")
        for x, y in (pts[0], pts[-1]):
            d.ellipse((x - n(10), y - n(10), x + n(10), y + n(10)), fill=(20, 20, 20), outline=col[sig], width=n(5))
        x, y = pts[-1]
        d.text((x + n(18), y), sig, font=big, fill=col[sig], anchor="lm", stroke_width=n(3), stroke_fill=(15, 15, 15))
    rows = {36: (y_top - n(60), 0), 23: (y_top - n(60), -190), 22: (y_top - n(120), 0), 21: (y_top - n(60), 215)}
    for sig, a, b in el.WIRES:
        x, y = at(c.PIN(a))
        ye, dx = rows[a]
        d.line([(x, y - n(12) if ye < y else y + n(12)), (x, ye)], fill=INK, width=n(4))
        if dx:
            d.line([(x, ye), (x + n(dx), ye)], fill=INK, width=n(4))
        w = d.textlength(names[a], font=big) / 2 + n(14)
        xc = x + n(dx)
        d.rounded_rectangle((xc - w, ye - n(22), xc + w, ye + n(22)), n(9), fill=INK)
        d.text((xc, ye), names[a], font=big, fill="white", anchor="mm")
    d.text((im.width / 2, y_bot + n(70)), "seen from above, the wires run underneath the boards", font=big, fill=INK, anchor="mm")
    x, y = at((c.OX0, 0))
    d.text((x - n(12), y), "USB", font=big, fill=INK, anchor="rm")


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
                draw_wiring(im, spec)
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

    neon = ((.50, .90, .16), .20, 0, True, 0., False, True)        # transparent neon green PETG
    galaxy = ((.020, .019, .021), .36, 0, True, 0., True)          # black PETG with glitter
    silver, gold = ((.72, .72, .74), .26, 1), ((.85, .68, .30), .3, 1)
    look = dict(lid=neon, base=galaxy, case_base=galaxy, case_lid=neon, micro_base=galaxy, micro_lid=neon, pico=((.012, .11, .035), .35), pico_pads=gold, usb=silver, shield=silver,
                bootsel=((.82, .82, .80), .4), led=((.75, .95, .70), .4), pico_smd=((.022, .022, .025), .4),
                sensor=((.028, .028, .03), .45), sensor_pads=gold, bmp=((.75, .75, .76), .3, 1), smd=((.10, .10, .105), .45), plug=((.018, .018, .02), .5),
                magnets=((.78, .78, .80), .18, 1), joints=((.75, .75, .76), .3, 1), wire_3V3=((.75, .03, .02), .4), wire_GND=((.03, .03, .035), .4),
                wire_SCL=((.85, .55, .03), .4), wire_SDA=((.03, .20, .75), .4))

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

    mats = {}
    for o in job["objects"]:
        add(o)
    if "cable" in job:
        x, y, z = job["cable"]
        bpy.ops.mesh.primitive_cylinder_add(radius=1.9, depth=260, location=(x - 128, y, z), rotation=(0, math.pi / 2, 0), vertices=48)
        bpy.context.object.data.materials.append(mat(*look["plug"]))
    if "dot" in job:                                             # illustrated glow of the LED window
        x, y, z = job["dot"]
        bpy.ops.mesh.primitive_circle_add(radius=1.2, fill_type="NGON", location=(x, y, z), vertices=64)
        bpy.context.object.data.materials.append(mat((.12, .85, .03), emit=2.6))
        li = bpy.data.lights.new("g", "POINT"); li.energy = 320; li.color = (.45, 1, .15); li.shadow_soft_size = 1.2
        l2 = bpy.data.lights.new("g2", "POINT"); l2.energy = 800; l2.color = (.35, 1, .10); l2.shadow_soft_size = .8; g2 = bpy.data.objects.new("g2", l2); g2.location = (x, y, z - 3.2); S.collection.objects.link(g2)
        g = bpy.data.objects.new("g", li); g.location = (x, y, z + 1.6); g.visible_camera = False; S.collection.objects.link(g)
    fl = bpy.data.meshes.new("floor"); q = 6000
    fl.from_pydata([(-q, -q, 0), (q, -q, 0), (q, q, 0), (-q, q, 0)], [], [(0, 1, 2, 3)]); fl.materials.append(mat((.62, .63, .63), .7))
    S.collection.objects.link(bpy.data.objects.new("floor", fl))

    def area(loc, size, energy):
        li = bpy.data.lights.new("a", "AREA"); li.size = size; li.energy = energy
        ob = bpy.data.objects.new("a", li); ob.location = loc
        ob.rotation_euler = (Vector((37, 0, 5)) - Vector(loc)).to_track_quat("-Z", "Y").to_euler()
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
