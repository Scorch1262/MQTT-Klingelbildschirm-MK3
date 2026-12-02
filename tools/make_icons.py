#!/usr/bin/env python3
"""Erzeugt die App-Symbole (web/icons/*.png) aus SVG – nur beim Entwickeln nötig.
Aufruf: python3 tools/make_icons.py   (braucht playwright + chromium)"""
import os
from playwright.sync_api import sync_playwright

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "web", "icons")

BG = '''<defs>
  <linearGradient id="bg" x1="0" y1="0" x2="0" y2="1">
    <stop offset="0" stop-color="#1d222a"/><stop offset="1" stop-color="#0a0c0f"/></linearGradient>
  <radialGradient id="glow" cx="0.5" cy="0.45" r="0.45">
    <stop offset="0" stop-color="#ff9142" stop-opacity="0.22"/><stop offset="1" stop-color="#ff9142" stop-opacity="0"/></radialGradient>
</defs>
<rect width="512" height="512" fill="url(#bg)"/>
<rect width="512" height="512" fill="url(#glow)"/>'''

# Klingel (Glocke) – Linien wie im Dashboard, kräftiger
BELL = '''<g transform="translate(236 226) scale(10.5) translate(-12 -12)">
  <path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9" fill="none" stroke="#ff9142" stroke-width="1.9"
        stroke-linecap="round" stroke-linejoin="round"/>
  <circle cx="12" cy="20.6" r="1.75" fill="#ff9142"/>
</g>
<g fill="none" stroke="#ff9142" stroke-width="15" stroke-linecap="round" opacity="0.5">
  <path d="M92 150 a150 150 0 0 0 0 130"/><path d="M380 150 a150 150 0 0 1 0 130"/>
</g>'''

GEAR = '''<g transform="translate(256 256) scale(0.82)">
  <g fill="#ff9142">''' + "".join(
    '<rect x="-26" y="-196" width="52" height="70" rx="10" transform="rotate(%d)"/>' % a for a in range(0, 360, 45)) + '''
  </g>
  <circle r="140" fill="#ff9142"/><circle r="62" fill="#14181e"/>
</g>'''


def badge(n):
    return ('<circle cx="388" cy="388" r="72" fill="#3ddc97" stroke="#0a0c0f" stroke-width="14"/>'
            '<text x="388" y="416" text-anchor="middle" font-family="Helvetica, Arial, sans-serif" '
            'font-size="82" font-weight="700" fill="#0a0c0f">%d</text>' % n)


ICONS = {
    "dashboard1": BG + BELL + badge(1),
    "dashboard2": BG + BELL + badge(2),
    "setup": BG + GEAR,
}
SIZES = {"apple-touch-icon": 180, "icon-192": 192, "icon-512": 512, "favicon": 32}

os.makedirs(OUT, exist_ok=True)
with sync_playwright() as p:
    b = p.chromium.launch()
    for name, body in ICONS.items():
        for kind, px in SIZES.items():
            pg = b.new_page(viewport={"width": px, "height": px})
            pg.set_content('<html><body style="margin:0;background:#0a0c0f">'
                           '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512" width="%d" height="%d">%s</svg>'
                           '</body></html>' % (px, px, body))
            pg.screenshot(path=os.path.join(OUT, "%s-%s.png" % (name, kind)), omit_background=False)
            pg.close()
    b.close()
print("Symbole erzeugt in", os.path.abspath(OUT))
