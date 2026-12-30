"""One command that keeps the print files, figures and readmes in step with the model.

    python tools/build.py                  everything that is out of date, in order
    python tools/build.py status           what is out of date (exit code 1 if anything is)
    python tools/build.py parts            stl/ and step/ only
    python tools/build.py check            fit check only
    python tools/build.py figures [NAME …] images/ (all outdated ones, or the named ones)
    python tools/build.py readme           generated blocks in README.md and the main readme
    python tools/build.py --main-readme ../../README.md     remember the project's main readme

Generated text sits between HTML comment markers. Edit the text here, not in the readmes;
everything outside the markers is left alone.
"""
import argparse
import hashlib
import json
import os
import pathlib
import re
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path[:0] = [str(ROOT), str(HERE)]
MANIFEST, CONFIG, FACTS = HERE / "manifest.json", HERE / "config.json", HERE / "facts.json"
PARTS = [ROOT / "stl" / f"isobar_case_{n}.stl" for n in ("base", "lid", "wall_plate", "lid_oled", "oled_test")]
PARTS += [ROOT / "step" / f"{n}.step" for n in ("isobar_case", "isobar_case_oled")]


def load(p):
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def save(p, data):
    p.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")


def digest(*chunks):
    h = hashlib.sha256()
    for x in chunks:
        h.update(x.replace(b"\r\n", b"\n") if isinstance(x, bytes) else x.encode())
    return h.hexdigest()[:16]


def wanted():
    """Fingerprint of the sources behind every output."""
    import render
    cad = digest((ROOT / "isobar_case.py").read_bytes())
    model = render.model_hash()
    out = {"parts": cad, "check": digest(model, (HERE / "check_fit.py").read_bytes())}
    for name, spec in render.figures().items():
        out[f"figure:{name}"] = digest(model, json.dumps(spec, sort_keys=True), str((render.SIZE, render.LOOK)))
    return out


def outdated():
    have, want = load(MANIFEST), wanted()
    old = [k for k, v in want.items() if have.get(k) != v]
    if not all(p.exists() for p in PARTS) and "parts" not in old:
        old.insert(0, "parts")
    for k in want:
        if k.startswith("figure:") and k not in old and not (ROOT / "images" / f"{k[7:]}.jpg").exists():
            old.append(k)
    return old


def done(*keys):
    have, want = load(MANIFEST), wanted()
    have = {k: v for k, v in have.items() if k in want}          # drop figures that no longer exist
    have.update({k: want[k] for k in keys})
    save(MANIFEST, have)


# ---------------------------------------------------------------- readme blocks
def main_readme():
    p = load(CONFIG).get("main_readme")
    return (ROOT / p).resolve() if p else None


def blocks():
    """(file, marker name, text) of every generated block."""
    import isobar_case as c
    f = load(FACTS)
    a, b, h = f["outer_mm"]
    g, letter = f["grams"], lambda col: chr(64 + col)
    row_p, row_s = c.PICO_ROW + 7, c.SENS_ROW
    s = c.SENS_COL
    facts = "\n".join([
        "| | |", "|---|---|",
        f"| Outside | {a} × {b} × {h} mm, +{c.PLATE_T:.0f} mm with the wall plate |",
        f"| Outside with the OLED lid | {a} × {b} × {f['oled_height_mm']} mm, +{c.PLATE_T:.0f} mm with the wall plate |",
        f"| Filament (PETG, upper limit) | base {g['base']} g, lid {g['lid']} g or OLED lid {g['lid_oled']} g, wall plate {g['wall_plate']} g |",
        f"| Header stack | {c.HEADER_H:.0f} mm (8.5 mm socket + 2.5 mm pin header) |",
        f"| Room under the perfboard | {c.UNDER:.0f} mm |",
        f"| USB opening | {c.USB_W:.0f} × {c.USB_H} mm, socket {f['usb_recess_mm']} mm behind the outer wall |",
        f"| Vent area | about {f['vent_mm2']:.0f} mm² |"])
    wiring = "\n".join([
        f"- **Pico:** letters {letter(c.PICO_COL)}–{letter(c.PICO_COL + 19)}, holes {c.PICO_ROW} and {row_p}, USB port at the {letter(c.PICO_COL)} end",
        f"- **Sensor header:** letters {letter(s)}–{letter(s + 6)}, hole {row_s}, chip side up, board pointing away from the Pico", "",
        f"| Wire | Pico (hole {row_p}) | Sensor (hole {row_s}) |", "|---|---|---|",
        f"| 3V3 | {letter(5)}: pin 36, 3V3 OUT | {letter(s)}: 3V3 |",
        f"| GND | {letter(18)}: pin 23, GND | {letter(s + 1)}: GND |",
        f"| SCL | {letter(19)}: pin 22, GP17 (I2C0) | {letter(s + 2)}: SCL |",
        f"| SDA | {letter(20)}: pin 21, GP16 (I2C0) | {letter(s + 3)}: SDA |"])
    from render import OLED_WIRES
    pin_letter = lambda pin: letter(c.PICO_COL + 40 - pin)
    note = {"SCL": ", GP27 (I2C1)", "SDA": ", GP26 (I2C1)", "GND": ", GND", "3V3": ", 3V3 OUT"}
    display = "\n".join([
        f"| Display pin | Wire goes to | Pico pin next to it (hole {row_p}) |", "|---|---|---|"] + [
        f"| {'VCC' if n == '3V3' else n} | {pin_letter(pin)}, hole {row_p + 1} | pin {pin}{note[n]} |" for n, _, pin in OLED_WIRES])
    out = [(ROOT / "README.md", n, t) for n, t in (("facts", facts), ("wiring", wiring), ("display-wiring", display))]
    main = main_readme()
    if main:
        base = pathlib.PurePath(os.path.relpath(ROOT, main.parent)).as_posix()
        img = lambda n, alt, w: f'<img src="{base}/images/{n}.jpg" alt="{alt}" width="{w}">'
        out.append((main, "isobar-case", "\n".join([
            f"PETG case for the Pico and the BMP581 board on a 5 × 7 cm perfboard, {a} × {b} × {h} mm, closed with a snap fit and four M2 screws. "
            "The isobar pattern on the lid has its low over the sensor vent and its high over the BOOTSEL hole; "
            "the onboard LED shines through a thin window next to it. A wall plate with keyholes and magnets is optional, "
            f"and a {f['oled_height_mm']} mm high lid takes a 1.3\" SH1106 OLED.", "",
            f"<p align=\"center\">{img('01_closed', 'Closed case with the status LED on', '70%')}</p>", "",
            "| Inside | Soldering map |", "|---|---|",
            f"| {img('02_open', 'Lid lifted off the base', '100%')} | {img('07_board_layout', 'Perfboard layout and the four I2C wires', '100%')} |", "",
            "| Lid | Wall mount |", "|---|---|",
            f"| {img('03_top', 'Lid from above with vent, BOOTSEL hole and LED window', '100%')} | {img('12_on_the_wall', 'Case mounted on a wall', '100%')} |", "",
            "| Lid with the 1.3\" OLED | Wiring with the display |", "|---|---|",
            f"| {img('13_oled', 'Case with the OLED lid', '100%')} | {img('15_oled_layout', 'Perfboard layout with the display wires', '100%')} |", "",
            f"Print files, parts list, assembly and all figures: [{base}/README.md]({base}/README.md)"])))
    return out


def put(text, name, body):
    start = f"<!-- {name}:start - generated by the case's tools/build.py, do not edit -->"
    end = f"<!-- {name}:end -->"
    block = f"{start}\n{body}\n{end}"
    pat = re.compile(rf"<!-- {re.escape(name)}:start.*?-->.*?<!-- {re.escape(name)}:end -->", re.S)
    if pat.search(text):
        return pat.sub(lambda _: block, text, count=1)
    if name != "isobar-case":
        raise SystemExit(f"README.md has lost its '{name}' markers; restore them")
    return text.rstrip("\n") + f"\n\n## 3D-printed case\n\n{block}\n"


def readmes(write):
    """Refresh the generated blocks; returns the files that were out of date."""
    if not FACTS.exists():
        return [ROOT / "README.md"]
    new, eol = {}, {}
    for path, name, body in blocks():
        if path not in new:
            raw = path.read_bytes().decode("utf-8") if path.exists() else f"# {path.parent.name}\n"
            eol[path] = "\r\n" if "\r\n" in raw else "\n"
            new[path] = raw.replace("\r\n", "\n")
        new[path] = put(new[path], name, body)
    changed = []
    for path, text in new.items():
        data = text.replace("\n", eol[path]).encode("utf-8")
        if not path.exists() or path.read_bytes() != data:
            changed.append(path)
            if write:
                path.write_bytes(data)
    return changed


# ---------------------------------------------------------------- steps
def parts():
    import isobar_case as c
    c.export_parts(ROOT)
    done("parts")
    print("parts: stl/ and step/ written")


def check():
    import check_fit
    if not check_fit.run():
        raise SystemExit("fit check failed, stopping before figures and readmes")
    done("check")


def figures(names):
    import render
    for n in names:
        render.render([n])
        done(f"figure:{n}")


def status():
    old = outdated()
    stale = readmes(write=False)
    for k in old:
        print("outdated:", k)
    for p in stale:
        print("outdated: generated block in", os.path.relpath(p, ROOT))
    if not main_readme():
        print("note: no main readme set (use --main-readme PATH)")
    if not old and not stale:
        print("everything is up to date")
    return not old and not stale


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("step", nargs="?", default="all", choices=["all", "status", "parts", "check", "figures", "readme"])
    ap.add_argument("names", nargs="*", help="figure names")
    ap.add_argument("--main-readme", metavar="PATH", help="main readme that shows the case (stored in tools/config.json)")
    a = ap.parse_args()
    if a.main_readme:
        p = pathlib.Path(a.main_readme).resolve()
        if p == ROOT / "README.md":
            raise SystemExit("that is the case's own readme; give the project's main readme")
        save(CONFIG, {"main_readme": pathlib.PurePath(os.path.relpath(p, ROOT)).as_posix()})
    if a.step == "status":
        sys.exit(0 if status() else 1)
    old = outdated()
    if a.step == "parts" or (a.step == "all" and "parts" in old):
        parts()
    if a.step == "check" or (a.step == "all" and ("check" in old or "parts" in old)):
        check()
    if a.step in ("all", "figures"):
        figures(a.names or [k[7:] for k in old if k.startswith("figure:")])
    if a.step in ("all", "readme"):
        for p in readmes(write=True):
            print("readme updated:", os.path.relpath(p, ROOT))
    if a.step == "all":
        sys.exit(0 if status() else 1)


if __name__ == "__main__":
    main()
