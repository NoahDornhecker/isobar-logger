"""Draws the app icon (the dial of the desktop viewer's gui/icons/app.svg) as layers of an adaptive icon. Needs playwright."""
import os, re, sys
from playwright.sync_api import sync_playwright
svg = open(sys.argv[1]).read()
out = os.path.join(os.path.dirname(__file__), "../app/src/main/res/mipmap-xxxhdpi")
body = re.sub(r"<rect.*?/>", "", svg[svg.index("</defs>") + 7:svg.index("</svg>")], flags=re.S)
defs = svg[svg.index("<defs>"):svg.index("</defs>") + 7]
mono = re.sub(r'(stroke)="(?!none)[^"]*"', r'\1="#FFFFFF"', body).replace('stroke-opacity="0.75"', 'stroke-opacity="0.6"')
with sync_playwright() as p:
    b = p.chromium.launch(); pg = b.new_page(viewport={"width": 432, "height": 432})
    for name, art in (("ic_launcher_foreground", body), ("ic_launcher_mono", mono)):
        # the dial (centre 128, 136; radius 92) fills the 66 dp that every launcher shows
        pg.set_content(f'<body style="margin:0;background:transparent"><svg xmlns="http://www.w3.org/2000/svg" width="432" height="432" viewBox="0 0 108 108" style="display:block">{defs}<g transform="translate(54 55) scale(.325) translate(-128 -132)">{art}</g></svg>')
        pg.screenshot(path=f"{out}/{name}.png", omit_background=True)
    b.close()
