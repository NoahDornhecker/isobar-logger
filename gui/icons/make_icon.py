"""
Draws the app icon: a brass barometer dial on a graphite tile, with a door pressure
pulse (sharp rise, damped ringing) as its "needle". Writes app.svg (large sizes),
app_small.svg (<= 32 px: no ticks, bolder strokes) and app.ico (Windows, 16-256 px).

    python gui/icons/make_icon.py
"""

import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CX, CY, R = 128.0, 136.0, 84.0  # dial


def pt(angle_deg: float, r: float) -> tuple[float, float]:
    a = math.radians(angle_deg)
    return CX + r * math.cos(a), CY - r * math.sin(a)


def svg(small: bool) -> str:
    arc_w = 24 if small else 15
    wave_w = 19 if small else 11
    a0, a1 = 225, -45  # dial from lower left over the top to lower right
    (x0, y0), (x1, y1) = pt(a0, R), pt(a1, R)
    ticks = ""
    if not small:
        for k in (0, 2, 3, 4, 6):  # not at 9 and 3 o'clock, where the trace ends
            ang = a0 - k * 45
            (xa, ya), (xb, yb) = pt(ang, R - 26), pt(ang, R - 17)
            ticks += f'<line x1="{xa:.1f}" y1="{ya:.1f}" x2="{xb:.1f}" y2="{yb:.1f}"/>'
    # door pulse: flat, steep rise, overshoot, damped ringing back to the baseline
    if small:
        wave = "M74 154 H92 L106 88 L120 178 L136 138 L150 160 L164 150 H182"
    else:
        wave = ("M80 152 H90 C96 152 99 92 105 92 C111 92 113 176 120 176 "
                "C127 176 129 136 135 136 C141 136 143 162 149 162 C155 162 157 146 163 146 "
                "C168 146 170 155 175 155 C178 155 179 152 182 152")
    return f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256">
  <defs>
    <linearGradient id="tile" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="#2E3740"/>
      <stop offset="1" stop-color="#171C21"/>
    </linearGradient>
    <linearGradient id="brass" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#E9C16A"/>
      <stop offset="0.55" stop-color="#C29236"/>
      <stop offset="1" stop-color="#94671C"/>
    </linearGradient>
  </defs>
  <rect x="8" y="8" width="240" height="240" rx="56" fill="url(#tile)"/>
  <rect x="9" y="9" width="238" height="238" rx="55" fill="none" stroke="#FFFFFF" stroke-opacity="0.07" stroke-width="2"/>
  <path d="M{x0:.1f} {y0:.1f} A{R} {R} 0 1 1 {x1:.1f} {y1:.1f}" fill="none" stroke="url(#brass)"
        stroke-width="{arc_w}" stroke-linecap="round"/>
  <g stroke="#93A0AD" stroke-opacity="0.75" stroke-width="5" stroke-linecap="round">{ticks}</g>
  <path d="{wave}" fill="none" stroke="#EEF1F4" stroke-width="{wave_w}" stroke-linecap="round" stroke-linejoin="round"/>
</svg>
'''


def main() -> None:
    for name, small in (("app.svg", False), ("app_small.svg", True)):
        with open(os.path.join(HERE, name), "w", encoding="utf-8") as f:
            f.write(svg(small))
    # Render with Qt, pack the sizes into one .ico with Pillow.
    from qtpy import QtCore, QtGui, QtSvg, QtWidgets
    from PIL import Image

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])  # noqa: F841
    images = []
    for size in (16, 20, 24, 32, 40, 48, 64, 128, 256):
        r = QtSvg.QSvgRenderer(os.path.join(HERE, "app_small.svg" if size <= 32 else "app.svg"))
        img = QtGui.QImage(size, size, QtGui.QImage.Format.Format_ARGB32)
        img.fill(QtCore.Qt.GlobalColor.transparent)
        p = QtGui.QPainter(img)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        r.render(p)
        p.end()
        buf = QtCore.QBuffer()
        buf.open(QtCore.QIODevice.OpenModeFlag.WriteOnly)
        img.save(buf, "PNG")
        import io
        images.append(Image.open(io.BytesIO(bytes(buf.data()))).convert("RGBA"))
    images[-1].save(os.path.join(HERE, "app.ico"), sizes=[im.size for im in images], append_images=images[:-1])
    images[-1].save(os.path.join(HERE, "app_256.png"))
    print("wrote app.svg, app_small.svg, app.ico, app_256.png")


if __name__ == "__main__":
    main()
